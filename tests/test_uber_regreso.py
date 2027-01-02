"""El regreso de Uber en producción todavía no permite vincular una tienda."""

import logging

import pytest


URL = "/uber-eats/oauth/callback"


def assert_privado(response):
    headers = response.headers
    assert headers["cache-control"] == "no-store"
    assert headers["pragma"] == "no-cache"
    assert headers["referrer-policy"] == "no-referrer"
    assert headers["x-robots-tag"] == "noindex, nofollow"
    assert "default-src 'none'" in headers["content-security-policy"]
    assert "frame-ancestors 'none'" in headers["content-security-policy"]
    assert "form-action 'none'" in headers["content-security-policy"]
    assert "set-cookie" not in headers


def test_regreso_sin_sesion_informa_que_no_se_conecto_la_tienda(client):
    response = client.get(URL, follow_redirects=False)
    assert response.status_code == 200
    assert_privado(response)
    assert response.headers["content-type"] == "text/html; charset=utf-8"
    assert response.headers["content-language"] == "es-MX"
    assert "No se conectó ninguna tienda" in response.text
    assert "Uber Eats" in response.text
    assert 'href="/aviso-de-privacidad"' in response.text
    for fragment in ("<form", "<script", "<iframe", "https://", "http://"):
        assert fragment not in response.text.lower()
    head = client.head(URL, follow_redirects=False)
    assert head.status_code == 200
    assert_privado(head)
    assert head.content == b""
    assert int(head.headers["content-length"]) == len(response.content)
    assert client.post(URL, data={"code": "descartar"}).status_code == 405
    assert client.get("/app/public/uber-regreso.html").status_code == 404


@pytest.mark.parametrize("suffix", [
    "?code=descartar",
    "?code=descartar&state=secreto&code=otro",
    "?state=secreto",
    "?error=access_denied&error_description=descartar",
    "?next=https%3A%2F%2Fdescartar.invalid",
    "/?code=descartar&state=secreto",
])
def test_regreso_descarta_parametros_sin_reenviarlos(client, caplog, suffix):
    caplog.set_level(logging.INFO, logger="jacaranda")
    private_values = ("descartar", "secreto", "access_denied")
    for method in ("GET", "HEAD"):
        response = client.request(method, URL + suffix, follow_redirects=False)
        assert response.status_code == 303
        assert response.headers["location"] == URL
        assert not response.content
        assert_privado(response)
        assert all(value not in str(response.headers) for value in private_values)
    landing = client.get(URL + suffix, follow_redirects=True)
    assert len(landing.history) == 1
    assert landing.status_code == 200
    assert landing.content == client.get(URL).content
    messages = [r.getMessage() for r in caplog.records if r.name.startswith("jacaranda")]
    assert any(URL in message for message in messages)
    assert all(value not in message for message in messages for value in private_values)
