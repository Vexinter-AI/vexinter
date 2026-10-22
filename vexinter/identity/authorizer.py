from __future__ import annotations

from .service import IdentityError


class IdentityAwareAuthorizer:
    """§9.2 con fail-closed (§14): sin credencial válida, no hay operación.

    La autenticación (¿quién?) la resuelve `assert_credential_valid`; la
    autorización (¿puede?) la resuelve la política del agente lógico. Además,
    la credencial debe PERTENECER a quien dice actuar: el agente (y la
    instancia, si se declara) del contexto tienen que coincidir con los de la
    credencial, para que un acto no quede atribuido a otro agente.
    """

    def __init__(self, identity_service):
        self._ids = identity_service

    def can_invoke(self, agent_id: str, tool_key: str,
                   instance_id: str | None = None,
                   credential_id: str | None = None) -> bool:
        if credential_id is None:
            return False
        try:
            cred = self._ids.assert_credential_valid(credential_id)
        except IdentityError:
            return False
        if cred.agent_id != agent_id:
            return False
        if instance_id is not None and cred.instance_id != instance_id:
            return False
        return self._ids.can_invoke_tool(credential_id, tool_key)