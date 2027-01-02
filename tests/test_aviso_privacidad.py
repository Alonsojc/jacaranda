"""El enlace para Uber debe funcionar sin iniciar sesión y sin abrir la caja."""

from html.parser import HTMLParser

from pydantic import SecretStr

from app.core.config import settings


URL = "/aviso-de-privacidad"


class AvisoHTML(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = set()
        self.links = []
        self.tags = set()

    def handle_starttag(self, tag, attrs):
        self.tags.add(tag)
        attrs = dict(attrs)
        if "id" in attrs:
            assert attrs["id"] not in self.ids
            self.ids.add(attrs["id"])
        if tag == "a":
            self.links.append(attrs["href"])


def test_aviso_publico_sin_sesion_ni_recursos_externos(client, monkeypatch):
    monkeypatch.setattr(settings, "UBER_EATS_PRODUCTION_WEBHOOK_SECRET", SecretStr("privado-no-publicar"))
    response = client.get(URL, follow_redirects=False)
    assert response.status_code == 200
    assert response.headers["content-type"] == "text/html; charset=utf-8"
    assert response.headers["content-language"] == "es-MX"
    assert "set-cookie" not in response.headers
    assert "default-src 'none'" in response.headers["content-security-policy"]
    assert response.headers["referrer-policy"] == "no-referrer"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert "privado-no-publicar" not in response.text
    assert "Jacaranda Repostería Mexicana" in response.text
    assert "Jacaranda POS" in response.text and "Uber Eats" in response.text
    assert "derechos ARCO" in response.text
    html = AvisoHTML()
    html.feed(response.text)
    assert not html.tags.intersection({"script", "iframe", "form", "object", "embed"})
    assert "mailto:jacaranda.flavors@gmail.com" in html.links
    assert "#derechos" in html.links
    assert all(
        link == "mailto:jacaranda.flavors@gmail.com" or (link.startswith("#") and link[1:] in html.ids)
        for link in html.links
    )


def test_aviso_solo_lectura_y_ruta_fija(client):
    response = client.get(URL)
    head = client.head(URL, follow_redirects=False)
    assert head.status_code == 200
    assert head.content == b""
    assert int(head.headers["content-length"]) == len(response.content)
    assert head.headers["content-type"] == response.headers["content-type"]
    assert client.get(URL + "?nombre=prueba").content == response.content
    assert client.post(URL).status_code == 405
    assert client.get(URL + "/index.html").status_code == 404
    assert client.get("/app/public/aviso-de-privacidad.html").status_code == 404
