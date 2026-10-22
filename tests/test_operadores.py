import pytest

from services.app import _parse_operators
from services.console import _issue, _session

TOKENS = {"ana": "token-ana-12345", "luis": "token-luis-1234"}


def test_los_operadores_se_leen_de_una_cadena_nombre_token():
    assert _parse_operators(
        "ana:token-ana-12345, luis:token-luis-1234") == TOKENS
    assert _parse_operators("") == {} and _parse_operators(None) == {}


@pytest.mark.parametrize("spec", [
    "ana",                                              # sin token
    "ana:corto",                                        # token corto
    "admin:token-largo-123456",                         # nombre reservado
    "an a:token-largo-123456",                          # nombre inválido
    "ana:token-largo-123456,luis:token-largo-123456",   # token repetido
    "ana:token-largo-123456,ana:otro-token-123456",     # nombre repetido
])
def test_una_configuracion_de_operadores_invalida_se_rechaza(spec):
    with pytest.raises(ValueError):
        _parse_operators(spec)


def test_la_cookie_de_sesion_no_se_puede_pasar_a_otro_operador():
    v = _issue(TOKENS["ana"], "ana")
    assert _session(TOKENS, v) == "ana"
    assert _session(TOKENS, "luis" + v[len("ana"):]) is None
    nombre, exp, sig = v.split(".")
    assert _session(TOKENS, f"{nombre}.{int(exp) + 1}.{sig}") is None
    assert _session(TOKENS, None) is None
    assert _session(TOKENS, "basura") is None