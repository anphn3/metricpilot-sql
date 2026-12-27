"""Principals and signed bearer tokens. What a person may see always comes from the current tenant file."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

import jwt

from metricpilot.core.clock import utcnow
from metricpilot.core.errors import AuthenticationError, ConfigError
from metricpilot.semantic.config import Permission, TenantModel, TenantRegistry

_ALGORITHM = "HS256"
_ISSUER = "metricpilot"


@dataclass(frozen=True)
class Principal:
    tenant_id: str
    user_id: str
    display_name: str
    role: str
    clearance: int
    tables: frozenset[str]
    permissions: frozenset[Permission]

    def has(self, permission: Permission) -> bool:
        return permission in self.permissions


def principal_for(tenant: TenantModel, user_id: str) -> Principal:
    user = tenant.user(user_id)
    if user is None:
        raise AuthenticationError("unknown user")
    role = tenant.role(user.role)
    return Principal(
        tenant_id=tenant.tenant_id,
        user_id=user.user_id,
        display_name=user.display_name,
        role=role.name,
        clearance=role.clearance,
        tables=frozenset(role.tables),
        permissions=frozenset(role.permissions),
    )


class TokenService:
    def __init__(self, secret: str, ttl_minutes: int) -> None:
        self._secret = secret
        self._ttl = timedelta(minutes=ttl_minutes)

    def issue(self, principal: Principal) -> str:
        now = utcnow()
        claims = {
            "iss": _ISSUER,
            "sub": principal.user_id,
            "tenant": principal.tenant_id,
            "role": principal.role,
            "iat": int(now.timestamp()),
            "exp": int((now + self._ttl).timestamp()),
        }
        return jwt.encode(claims, self._secret, algorithm=_ALGORITHM)

    def verify(self, token: str, registry: TenantRegistry) -> Principal:
        try:
            claims = jwt.decode(
                token,
                self._secret,
                algorithms=[_ALGORITHM],
                issuer=_ISSUER,
                options={"require": ["exp", "sub", "iss"]},
            )
        except jwt.PyJWTError as exc:
            raise AuthenticationError("invalid or expired token") from exc
        try:
            tenant = registry.get(str(claims.get("tenant", "")))
        except ConfigError as exc:
            raise AuthenticationError("invalid or expired token") from exc
        principal = principal_for(tenant, str(claims["sub"]))
        if principal.role != claims.get("role"):
            raise AuthenticationError("the role in this token is out of date; sign in again")
        return principal
