"""Getting tokens and checking tokens. This is the heart of the POC."""
import time

import httpx
import jwt

from .config import ISSUER
from .log import hop


def http(**kw) -> httpx.AsyncClient:
    # trust_env=False keeps these local calls away from a corporate proxy.
    return httpx.AsyncClient(trust_env=False, timeout=kw.pop("timeout", 90), **kw)


class TokenClient:
    """Gets one token per destination with the OAuth client credentials grant."""

    def __init__(self, client_id: str, client_secret: str):
        self.client_id, self.client_secret = client_id, client_secret
        self._cache: dict[str, tuple[str, float]] = {}

    async def get(self, scope: str, resource: str | None = None) -> str:
        token, good_until = self._cache.get(scope, ("", 0))
        if time.time() < good_until:
            return token
        form = {"grant_type": "client_credentials", "scope": scope}
        if resource:
            form["resource"] = resource  # RFC 8707. Keycloak versions without support ignore it.
        async with http() as c:
            r = await c.post(f"{ISSUER}/protocol/openid-connect/token", data=form,
                             auth=(self.client_id, self.client_secret))
        r.raise_for_status()
        body = r.json()
        self._cache[scope] = (body["access_token"], time.time() + body["expires_in"] - 15)
        hop(self.client_id, f"got a token allowing: {scope}")
        return body["access_token"]


class BadToken(Exception):
    pass


class Verifier:
    """Checks signature, issuer, expiry and audience against the issuer's public keys."""

    def __init__(self, audience: str):
        self.audience = audience
        self._keys: dict[str, jwt.PyJWK] = {}
        self._fetched = 0.0

    async def _key(self, kid: str):
        # Unknown key: refetch, but not more than once every 10 seconds.
        if kid not in self._keys and time.time() - self._fetched > 10:
            self._fetched = time.time()
            async with http(timeout=10) as c:
                r = await c.get(f"{ISSUER}/protocol/openid-connect/certs")
            r.raise_for_status()
            self._keys = {k["kid"]: jwt.PyJWK(k) for k in r.json()["keys"] if k.get("use", "sig") == "sig"}
        if kid not in self._keys:
            raise BadToken("signed with an unknown key")
        return self._keys[kid].key

    async def check(self, token: str) -> dict:
        try:
            key = await self._key(jwt.get_unverified_header(token).get("kid", ""))
            return jwt.decode(token, key, algorithms=["RS256"], issuer=ISSUER, audience=self.audience,
                              options={"require": ["exp", "iss", "aud"]})
        except jwt.InvalidAudienceError:
            raise BadToken(f"not made out to {self.audience}")
        except jwt.ExpiredSignatureError:
            raise BadToken("expired")
        except jwt.PyJWTError as e:
            raise BadToken(f"not valid ({type(e).__name__})")


def scopes(claims: dict) -> list[str]:
    return claims.get("scope", "").split()


def bearer(headers) -> str | None:
    kind, _, token = headers.get("authorization", "").partition(" ")
    return token if kind.lower() == "bearer" and token else None
