"""Tests para delivery tracking."""

from datetime import date


class TestDelivery:

    def _crear_pedido(self, client, auth_headers):
        resp = client.post("/api/v1/pedidos/", json={
            "cliente_nombre": "Cliente Delivery",
            "cliente_telefono": "4421234567",
            "fecha_entrega": date.today().isoformat(),
            "hora_entrega": "14:00",
            "lugar_entrega": "Av. Universidad 100, Querétaro",
            "origen": "whatsapp",
            "detalles": [{"descripcion": "Pastel Chocolate", "cantidad": 1, "precio_unitario": "500.00"}],
        }, headers=auth_headers)
        assert resp.status_code == 200, resp.text
        return resp.json()

    def _preparar_pedido(self, client, auth_headers, pedido_id):
        """Move pedido to LISTO state."""
        client.patch(f"/api/v1/pedidos/{pedido_id}",
                     json={"estado": "confirmado"}, headers=auth_headers)
        client.patch(f"/api/v1/pedidos/{pedido_id}",
                     json={"estado": "en_preparacion"}, headers=auth_headers)
        client.patch(f"/api/v1/pedidos/{pedido_id}",
                     json={"estado": "listo"}, headers=auth_headers)

    def test_marcar_en_ruta(self, client, auth_headers):
        ped = self._crear_pedido(client, auth_headers)
        self._preparar_pedido(client, auth_headers, ped["id"])
        resp = client.post(f"/api/v1/delivery/{ped['id']}/en-ruta", json={
            "repartidor_nombre": "Juan Pérez",
            "repartidor_telefono": "4429876543",
        }, headers=auth_headers)
        assert resp.status_code == 200, resp.text
        assert resp.json()["estado"] == "en_ruta"

    def test_marcar_entregado(self, client, auth_headers):
        ped = self._crear_pedido(client, auth_headers)
        self._preparar_pedido(client, auth_headers, ped["id"])
        client.post(f"/api/v1/delivery/{ped['id']}/en-ruta", json={
            "repartidor_nombre": "Juan",
        }, headers=auth_headers)
        resp = client.post(f"/api/v1/delivery/{ped['id']}/entregado",
                           headers=auth_headers)
        assert resp.status_code == 200, resp.text
        assert resp.json()["estado"] == "entregado"

    def test_listar_en_ruta(self, client, auth_headers):
        resp = client.get("/api/v1/delivery/en-ruta", headers=auth_headers)
        assert resp.status_code == 200
        assert isinstance(resp.json(), list)

    def test_resumen_de_reparto_separa_recogidas_y_domicilios(self, client, auth_headers):
        inicial = client.get("/api/v1/delivery/dashboard", headers=auth_headers).json()
        pedido = self._crear_pedido(client, auth_headers)
        url = f"/api/v1/pedidos/{pedido['id']}/estado"
        for estado in ("confirmado", "entregado"):
            assert client.patch(url, json={"estado": estado}, headers=auth_headers).status_code == 200
        otro = self._crear_pedido(client, auth_headers)
        self._preparar_pedido(client, auth_headers, otro["id"])
        destino = {"direccion_entrega": "Calle de prueba 12", "referencia_entrega": "Puerta azul"}
        assert client.patch(f"/api/v1/pedidos/{otro['id']}", json=destino, headers=auth_headers).status_code == 200
        reparto = f"/api/v1/delivery/{otro['id']}"
        salida = client.post(reparto + "/en-ruta", json={"repartidor_nombre": "Prueba"}, headers=auth_headers)
        assert salida.status_code == 200
        en_ruta = client.get("/api/v1/delivery/en-ruta", headers=auth_headers).json()
        actual = next(p for p in en_ruta if p["id"] == otro["id"])
        assert {k: actual[k] for k in destino} == destino
        publico = client.get("/api/v1/delivery/tracking/" + otro["folio"]).json()
        assert not set(destino).intersection(publico)
        assert client.post(reparto + "/entregado", headers=auth_headers).status_code == 200
        final = client.get("/api/v1/delivery/dashboard", headers=auth_headers).json()
        assert final["entregados_hoy"] == inicial["entregados_hoy"] + 1
        assert final["en_ruta"] == inicial["en_ruta"]

    def test_tracking_publico(self, client, auth_headers):
        ped = self._crear_pedido(client, auth_headers)
        folio = ped["folio"]
        resp = client.get(f"/api/v1/delivery/tracking/{folio}")
        assert resp.status_code == 200
        data = resp.json()
        assert data["folio"] == folio
        assert data["estado"] == "recibido"
        assert data["fecha_entrega"] == ped["fecha_entrega"]
        assert data["hora_entrega"] == "14:00"
        assert not {"cliente_nombre", "cliente_telefono", "lugar_entrega"}.intersection(data)

    def test_seguimiento_publico_muestra_avance_sin_identificar_a_personas(self, client, auth_headers):
        ped = self._crear_pedido(client, auth_headers)
        self._preparar_pedido(client, auth_headers, ped["id"])
        ruta = f"/api/v1/delivery/{ped['id']}"
        publico = "/api/v1/delivery/tracking/" + ped["folio"]
        assert client.post(ruta + "/en-ruta", json={
            "repartidor_nombre": "Repartidor de prueba", "repartidor_telefono": "4429876543",
        }, headers=auth_headers).status_code == 200
        avance = client.get(publico).json()
        assert set(avance) == {"folio", "estado", "fecha_entrega", "hora_entrega", "en_ruta_en", "entregado_en"}
        assert avance["estado"] == "en_ruta" and avance["en_ruta_en"] and not avance["entregado_en"]
        assert client.post(ruta + "/entregado", headers=auth_headers).status_code == 200
        final = client.get(publico).json()
        assert set(final) == set(avance)
        assert final["estado"] == "entregado" and final["entregado_en"]

    def test_tracking_folio_inexistente(self, client):
        resp = client.get("/api/v1/delivery/tracking/NOEXISTE")
        assert resp.status_code == 404

    def test_dashboard_delivery(self, client, auth_headers):
        resp = client.get("/api/v1/delivery/dashboard", headers=auth_headers)
        assert resp.status_code == 200
        data = resp.json()
        assert "en_ruta" in data
        assert "entregados_hoy" in data

    def test_en_ruta_pedido_inexistente(self, client, auth_headers):
        resp = client.post("/api/v1/delivery/99999/en-ruta", json={
            "repartidor_nombre": "Test",
        }, headers=auth_headers)
        assert resp.status_code == 404

    def test_no_permite_en_ruta_sin_estar_listo(self, client, auth_headers):
        ped = self._crear_pedido(client, auth_headers)
        resp = client.post(f"/api/v1/delivery/{ped['id']}/en-ruta", json={
            "repartidor_nombre": "Juan",
        }, headers=auth_headers)
        assert resp.status_code == 400

    def test_no_permite_entregar_sin_estar_en_ruta(self, client, auth_headers):
        ped = self._crear_pedido(client, auth_headers)
        self._preparar_pedido(client, auth_headers, ped["id"])
        resp = client.post(f"/api/v1/delivery/{ped['id']}/entregado",
                           headers=auth_headers)
        assert resp.status_code == 400

    def test_entregar_no_marca_pagado(self, client, auth_headers):
        ped = self._crear_pedido(client, auth_headers)
        self._preparar_pedido(client, auth_headers, ped["id"])
        client.post(f"/api/v1/delivery/{ped['id']}/en-ruta", json={
            "repartidor_nombre": "Juan",
        }, headers=auth_headers)
        resp = client.post(f"/api/v1/delivery/{ped['id']}/entregado",
                           headers=auth_headers)
        assert resp.status_code == 200
        detalle = client.get(f"/api/v1/pedidos/{ped['id']}", headers=auth_headers)
        assert detalle.json()["pagado"] is False

    def test_sin_autenticacion(self, client):
        resp = client.get("/api/v1/delivery/en-ruta")
        assert resp.status_code in (401, 403)

    def test_pedido_response_incluye_campos_delivery(self, client, auth_headers):
        ped = self._crear_pedido(client, auth_headers)
        resp = client.get(f"/api/v1/pedidos/{ped['id']}", headers=auth_headers)
        assert resp.status_code == 200
        data = resp.json()
        assert "repartidor_nombre" in data
        assert "en_ruta_en" in data
        assert "costo_envio" in data
