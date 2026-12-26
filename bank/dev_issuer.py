"""A tiny stand-in for Keycloak, so the POC runs without containers. For local demos only.

It offers the same addresses and the same kind of token as Keycloak, so no other file changes."""
import base64
import os
import secrets
import time

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from starlette.applications import Starlette
from starlette.responses import JSONResponse, PlainTextResponse
from starlette.routing import Mount, Route

from .config import ISSUER, SCOPE_AUDIENCE

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
KID = secrets.token_hex(8)
CLIENTS = {  # client id: (secret, permissions it may ask for)
    "bank-assistant": (os.getenv("ASSISTANT_SECRET", ""), {"tx:read", "card:freeze", "dispute:write", "refund:request"}),
    "core-banking": (os.getenv("CORE_SECRET", ""), {"fraud:assess"}),
}


async def token(request):
    form = await request.form()
    cid, secret = form.get("client_id", ""), form.get("client_secret", "")
    kind, _, value = request.headers.get("authorization", "").partition(" ")
    if kind.lower() == "basic":
        try:
            cid, _, secret = base64.b64decode(value).decode().partition(":")
        except ValueError:
            pass
    known, allowed = CLIENTS.get(cid, ("", set()))
    if not known or not secrets.compare_digest(known.encode(), str(secret).encode()):
        return JSONResponse({"error": "invalid_client"}, 401)
    if form.get("grant_type") != "client_credentials":
        return JSONResponse({"error": "unsupported_grant_type"}, 400)
    wanted = str(form.get("scope", "")).split()
    if not wanted or not set(wanted) <= allowed:
        return JSONResponse({"error": "invalid_scope"}, 400)
    now = int(time.time())
    audience = sorted({SCOPE_AUDIENCE[s] for s in wanted})
    claims = {"iss": ISSUER, "azp": cid, "aud": audience[0] if len(audience) == 1 else audience,
              "scope": " ".join(wanted), "iat": now, "exp": now + 300, "jti": secrets.token_hex(8)}
    return JSONResponse({"access_token": jwt.encode(claims, KEY, "RS256", {"kid": KID}), "token_type": "Bearer",
                         "expires_in": 300, "scope": claims["scope"]}, headers={"Cache-Control": "no-store"})


async def certs(_):
    return JSONResponse({"keys": [{**jwt.algorithms.RSAAlgorithm.to_jwk(KEY.public_key(), as_dict=True),
                                   "kid": KID, "use": "sig", "alg": "RS256"}]})


async def discovery(_):
    p = f"{ISSUER}/protocol/openid-connect"
    return JSONResponse({"issuer": ISSUER, "token_endpoint": f"{p}/token", "jwks_uri": f"{p}/certs",
                         "grant_types_supported": ["client_credentials"], "response_types_supported": [],
                         "token_endpoint_auth_methods_supported": ["client_secret_basic", "client_secret_post"]})


app = Starlette(routes=[Route("/healthz", lambda r: PlainTextResponse("ok")), Mount("/realms/bank", routes=[
    Route("/protocol/openid-connect/token", token, methods=["POST"]),
    Route("/protocol/openid-connect/certs", certs), Route("/.well-known/openid-configuration", discovery)])])
