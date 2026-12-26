"""Shared A2A pieces: a protected agent server and a client that calls one."""
import json

from a2a.client import A2ACardResolver, ClientConfig, ClientFactory
from a2a.helpers import (get_data_parts, new_data_part, new_message, new_task_from_user_message)
from a2a.server.agent_execution import AgentExecutor
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.routes import create_agent_card_routes, create_jsonrpc_routes
from a2a.server.tasks import InMemoryTaskStore, TaskUpdater
from a2a.types.a2a_pb2 import (AgentCapabilities, AgentCard, AgentInterface, AgentSkill, ClientCredentialsOAuthFlow,
                               OAuth2SecurityScheme, OAuthFlows, Role, SecurityRequirement, SecurityScheme,
                               SendMessageRequest, StringList, TaskState)
from starlette.applications import Starlette
from starlette.responses import JSONResponse, PlainTextResponse
from starlette.routing import Route

from .auth import BadToken, TokenClient, Verifier, bearer, http, scopes
from .config import ISSUER
from .log import hop


class Guard:
    """Refuses a request before the agent sees it. Only the Agent Card and health check are public."""

    PUBLIC = {"/.well-known/agent-card.json", "/healthz"}

    def __init__(self, app, name: str, scope: str):
        self.app, self.name, self.scope, self.verifier = app, name, scope, Verifier(name)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"] in self.PUBLIC:
            return await self.app(scope, receive, send)
        headers = {k.decode().lower(): v.decode("latin-1") for k, v in scope["headers"]}
        token = bearer(headers)
        if not token:
            return await self._refuse(401, "", "no token", scope, receive, send)
        try:
            claims = await self.verifier.check(token)
        except BadToken as e:
            return await self._refuse(401, "invalid_token", str(e), scope, receive, send)
        if self.scope not in scopes(claims):
            return await self._refuse(403, "insufficient_scope", f"needs {self.scope}", scope, receive, send)
        hop(self.name, f"200 token accepted from {claims.get('azp', '?')}")
        await self.app(scope, receive, send)

    async def _refuse(self, status, error, why, *asgi):
        hop(self.name, f"{status} refused: {why}")
        parts = [f'error="{error}"', f'error_description="{why}"'] if error else ['realm="bank"']
        if status == 403:
            parts.append(f'scope="{self.scope}"')
        await JSONResponse({"error": error or "unauthorized", "error_description": why}, status,
                           {"WWW-Authenticate": "Bearer " + ", ".join(parts)})(*asgi)


class _Executor(AgentExecutor):
    def __init__(self, work):
        self.work = work

    async def execute(self, context, event_queue):
        task = context.current_task or new_task_from_user_message(context.message)
        await event_queue.enqueue_event(task)
        updater = TaskUpdater(event_queue, task.id, task.context_id)
        try:
            data = get_data_parts(context.message.parts)
            if not data or not isinstance(data[0], dict):
                raise ValueError("expected one structured data part")
            answer = await self.work(data[0])
        except ValueError as e:
            await updater.update_status(TaskState.TASK_STATE_FAILED,
                                        message=new_message([new_data_part({"error": str(e)})]))
            return
        await updater.add_artifact([new_data_part(answer)], name="answer")
        await updater.update_status(TaskState.TASK_STATE_COMPLETED)

    async def cancel(self, context, event_queue):
        raise NotImplementedError("these tasks are too short to cancel")


def agent_app(*, name: str, title: str, about: str, url: str, scope: str, skill: AgentSkill, work):
    card = AgentCard(
        name=title, description=about, version="1.0.0", capabilities=AgentCapabilities(streaming=False),
        supported_interfaces=[AgentInterface(url=f"{url}/", protocol_binding="JSONRPC", protocol_version="1.0")],
        default_input_modes=["application/json"], default_output_modes=["application/json"], skills=[skill],
        security_schemes={"oauth": SecurityScheme(oauth2_security_scheme=OAuth2SecurityScheme(
            flows=OAuthFlows(client_credentials=ClientCredentialsOAuthFlow(
                token_url=f"{ISSUER}/protocol/openid-connect/token", scopes={scope: about}))))},
        security_requirements=[SecurityRequirement(schemes={"oauth": StringList(list=[scope])})],
    )
    handler = DefaultRequestHandler(agent_executor=_Executor(work), task_store=InMemoryTaskStore(), agent_card=card)
    app = Starlette(routes=[Route("/healthz", lambda r: PlainTextResponse("ok")),
                            *create_agent_card_routes(card), *create_jsonrpc_routes(handler, "/")])
    return Guard(app, name, scope)


async def call_agent(url: str, tokens: TokenClient, expected_scope: str, payload: dict) -> dict:
    """Read the Agent Card, get a token for that agent, send the message, return the answer."""
    async with http() as c:
        card = await A2ACardResolver(c, url).get_agent_card()
        hop(tokens.client_id, f"read the Agent Card of {card.name}")
        wanted = {s for r in card.security_requirements for lst in r.schemes.values() for s in lst.list}
        if wanted != {expected_scope}:  # a card must not talk us into asking for something else
            raise RuntimeError(f"{card.name} asks for unexpected permissions")
        if any(not i.url.startswith(url + "/") for i in card.supported_interfaces):  # nor send the token elsewhere
            raise RuntimeError(f"{card.name} points to an unexpected address")
        c.headers["Authorization"] = f"Bearer {await tokens.get(expected_scope)}"
        client = ClientFactory(ClientConfig(httpx_client=c, streaming=False)).create(card)
        message = new_message([new_data_part(payload)], role=Role.ROLE_USER)
        task = None
        async for event in client.send_message(SendMessageRequest(message=message)):
            if event.HasField("task"):
                task = event.task
    if task is None or task.status.state != TaskState.TASK_STATE_COMPLETED or not task.artifacts:
        why = get_data_parts(task.status.message.parts) if task else "no task"
        raise RuntimeError(f"{card.name} could not finish: {json.dumps(why)}")
    return get_data_parts(task.artifacts[0].parts)[0]
