from fastapi.testclient import TestClient

from services.app import make_app
from vexinter.core.store import InMemoryEventStore
from vexinter.demo import CrmSystem


def _consola(**kw):
    return make_app(store=InMemoryEventStore(), adapters=[CrmSystem()],
                    dev_mode=False, admin_token="tok", **kw)


class _Reloj:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def test_el_login_se_bloquea_tras_varios_intentos_fallidos():
    from services.console import LoginLimiter
    app = _consola()
    reloj = _Reloj()
    app.state.login_limiter = LoginLimiter(max_fails=3, lock_s=60, clock=reloj)
    c = TestClient(app)
    for _ in range(3):
        r = c.post("/console/login", data={"token": "malo"},
                   follow_redirects=False)
        assert r.status_code == 200
    r = c.post("/console/login", data={"token": "tok"},
               follow_redirects=False)
    assert r.status_code == 429            # bloqueado aunque sea el correcto
    reloj.t += 61
    r = c.post("/console/login", data={"token": "tok"},
               follow_redirects=False)
    assert r.status_code == 303


def test_un_acierto_reinicia_los_intentos_fallidos():
    from services.console import LoginLimiter
    app = _consola()
    app.state.login_limiter = LoginLimiter(max_fails=3, lock_s=60,
                                           clock=_Reloj())
    c = TestClient(app)
    for _ in range(2):
        c.post("/console/login", data={"token": "malo"},
               follow_redirects=False)
    assert c.post("/console/login", data={"token": "tok"},
                  follow_redirects=False).status_code == 303
    for _ in range(2):
        r = c.post("/console/login", data={"token": "malo"},
                   follow_redirects=False)
        assert r.status_code == 200        # el conteo empezó de cero


def test_los_fallos_viejos_no_cuentan_para_el_bloqueo():
    from services.console import LoginLimiter
    reloj = _Reloj()
    lim = LoginLimiter(max_fails=3, window_s=100, lock_s=60, clock=reloj)
    lim.failure("1.2.3.4")
    lim.failure("1.2.3.4")
    reloj.t += 101
    lim.failure("1.2.3.4")
    assert lim.blocked("1.2.3.4") == 0
    lim.failure("1.2.3.4")
    lim.failure("1.2.3.4")
    assert lim.blocked("1.2.3.4") > 0
    assert lim.blocked("5.6.7.8") == 0


def test_la_cookie_de_sesion_es_secure_solo_si_se_pide(monkeypatch):
    monkeypatch.setenv("VEXINTER_COOKIE_SECURE", "1")
    r = TestClient(_consola()).post("/console/login", data={"token": "tok"},
                                    follow_redirects=False)
    ck = r.headers["set-cookie"].lower()
    assert "secure" in ck and "httponly" in ck and "samesite=lax" in ck
    monkeypatch.delenv("VEXINTER_COOKIE_SECURE")
    r2 = TestClient(_consola()).post("/console/login", data={"token": "tok"},
                                    follow_redirects=False)
    assert "secure" not in r2.headers["set-cookie"].lower()


def test_los_mensajes_de_la_consola_viajan_codificados_en_la_url():
    app = make_app(store=InMemoryEventStore(), adapters=[CrmSystem()],
                  dev_mode=True)
    c = TestClient(app)
    datos = {"agent_id": "x&y#z", "allowed_tools": "",
            "allowed_recipients": ""}
    c.post("/console/agents/enroll", data=datos, follow_redirects=False)
    r = c.post("/console/agents/enroll", data=datos,
              follow_redirects=False)                      # repetido: error
    loc = r.headers["location"]
    assert "%26" in loc and "%23" in loc and "&amp;" not in loc
    pagina = c.get(loc).text
    assert "x&amp;y#z" in pagina and "&amp;amp;" not in pagina


def test_la_interfaz_compilada_se_sirve_en_ui(tmp_path, monkeypatch):
    (tmp_path / "index.html").write_text("<html>hola ui</html>")
    monkeypatch.setenv("VEXINTER_UI_DIST", str(tmp_path))
    app = make_app(store=InMemoryEventStore(), adapters=[CrmSystem()],
                   dev_mode=True)
    r = TestClient(app).get("/app/")
    assert r.status_code == 200 and "hola ui" in r.text


def test_la_interfaz_resuelve_rutas_del_cliente_al_recargar(tmp_path,
                                                            monkeypatch):
    (tmp_path / "index.html").write_text("<html>hola ui</html>")
    monkeypatch.setenv("VEXINTER_UI_DIST", str(tmp_path))
    app = make_app(store=InMemoryEventStore(), adapters=[CrmSystem()],
                   dev_mode=True)
    r = TestClient(app).get("/app/tasks/task_123")
    assert r.status_code == 200 and "hola ui" in r.text


def test_un_archivo_de_la_interfaz_que_no_existe_sigue_siendo_404(tmp_path,
                                                                  monkeypatch):
    (tmp_path / "index.html").write_text("<html>hola ui</html>")
    monkeypatch.setenv("VEXINTER_UI_DIST", str(tmp_path))
    app = make_app(store=InMemoryEventStore(), adapters=[CrmSystem()],
                   dev_mode=True)
    assert TestClient(app).get("/app/assets/no-existe.js").status_code == 404
