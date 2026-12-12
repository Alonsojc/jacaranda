# Uber Eats en caja

En **Venta → Uber Eats**, la persona en caja registra una venta con los precios de ese canal. Abrir esta pantalla no mantiene la tienda conectada ni acepta pedidos.

La aplicación de caja permite revisar el catálogo y consultar una tienda de prueba. La recepción de pedidos se ensaya en un servicio independiente. Conserva Uber Eats Orders como respaldo hasta validar la operación de la tienda con Uber y en el iPad.

## Comprobar el acceso de prueba

En **Conexión Uber Eats**, el administrador puede revisar precios, existencias y presentaciones. El identificador local propuesto permanece estable aunque cambie el nombre del producto. Hay que vincularlo con el artículo y la presentación correctos del menú de Uber.

Configura las variables privadas del servidor solo con datos de [Testing](https://developer.uber.com/docs/eats/guides/sandbox).

```dotenv
UBER_EATS_SANDBOX_ENABLED=true
UBER_EATS_SANDBOX_CLIENT_ID=<client-id-de-testing>
UBER_EATS_SANDBOX_CLIENT_SECRET=<secreto-de-testing>
UBER_EATS_SANDBOX_STORE_ID=<store-id-de-pruebas>
```

Sin credenciales o con la opción apagada, el diagnóstico queda deshabilitado. El enlace público del restaurante no acredita el identificador de la tienda.

| Operación administrativa | Qué comprueba |
| --- | --- |
| `GET /api/v1/uber-eats/preparacion` | Catálogo local y configuración sin secretos |
| `POST /api/v1/uber-eats/probar-conexion` | Acceso con `client_credentials` y permiso `eats.store` a la tienda TEST |

El servidor obtiene el token en `sandbox-login.uber.com/oauth/v2/token` y consulta `GET https://test-api.uber.com/v1/eats/stores/{store_id}`. La prueba local `python -m pytest -q tests/test_uber_eats.py` simula la red.

## Antes de operar una tienda real

1. Confirma con Uber los [permisos de producción](https://developer.uber.com/docs/eats/guides/going-live), la sucursal y el [modo de operación sin Orders al frente](https://help.uber.com/merchants-and-restaurants/article/-do-i-still-need-a-tablet-if-i-am-pos-integrated?nodeId=98105c86-944d-40ad-b9f0-3abea73005a9). Acuerda cómo volver a Orders en caso de falla.
2. Valida firma, aplicación y tienda de cada [aviso](https://developer.uber.com/docs/eats/guides/webhooks). Guarda el evento una vez antes de responder. Consulta el pedido por la API autenticada. El acuse de recibo y la aceptación son pasos independientes.
3. Prueba en el iPad pedidos inmediatos y programados, alergias, cancelaciones, avisos repetidos o fuera de orden, desconexión, pantalla bloqueada e impresión con Easy POS Print.
4. Comprueba una sola venta y salida de inventario por pedido, incluso después de reimprimir. Conserva los importes de Uber. Separa cobro por plataforma, efectivo y terminales. Concilia descuentos, comisiones y depósito.
5. Revisa horarios, impuestos, precios, modificadores y existencias antes de autorizar cambios al menú o vincular la tienda.
