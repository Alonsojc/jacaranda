# Uber Eats en caja

En **Venta → Uber Eats**, la persona en caja registra una venta con los precios de ese canal. Abrir esta pantalla no mantiene la tienda conectada ni acepta pedidos.

## Practicar sin tocar la tienda

1. Con una cuenta administradora con permiso de edición en caja, abre **Venta → Uber Eats → Pedidos y menú**. También puedes entrar desde **Listas → Productos → Conexión Uber Eats → Ver pedidos y menú**.
2. En **Pedidos**, elige **Ensayar un pedido**. Revisa artículos, cantidades, alergias y notas. Practica aceptar y marcar listo. Vuelve a empezar y prueba el rechazo o la cancelación con un motivo específico.
3. Sal del ensayo. El ejemplo se borra al salir y nunca genera una venta, un envío a Uber ni una salida de inventario.
4. En **Menú**, filtra las presentaciones con precio, agotadas o sin precio. Con la operación deshabilitada se muestran los datos de caja. Falta compararlos con el menú real cuando se autorice el acceso.
5. En **Conexión**, comprueba por separado los permisos de pedidos, menú y registro de ventas. La aprobación de la aplicación no enciende estos controles.

## Cuando se autorice la operación

Mantén **Uber Eats Orders** disponible. La bandeja se actualiza con la aplicación abierta, visible y en línea. Con la pantalla bloqueada, interrupciones de red o avisos de cambio, revisa el pedido en Orders antes de entregarlo. Nunca repitas una acción cuyo resultado esté pendiente.

- **Pedidos.** Abre el pedido, verifica la hora y confirma con cocina. Ante una alerta de alergia, asegúrate de que se pueda cumplir la instrucción antes de aceptar. Si la tienda no puede hacerlo, indica el motivo. Tras solicitar una cancelación, espera la confirmación de Uber.
- **Caja.** No captures un pedido dos veces. Solo administración puede registrar un pedido concluido que se aceptó desde aquí. Comprueba primero que nadie lo haya registrado a mano. El folio queda pendiente de conciliación con la plataforma, sin efectivo ni cobro con terminal. Los pagos, comisiones, diferencias e incidencias se revisan por separado.
- **Cambios después de aceptar.** Si cambian las cantidades, la presentación asociada, el empaque o los datos fiscales, caja bloquea el registro. Revisa lo preparado con cocina y la entrega en Orders antes de conciliar el inventario.
- **Menú.** Compara nombre, tamaño y precio antes de relacionar cada presentación. Los cambios de precio, disponibilidad y pausa requieren una confirmación adicional. Antes de que termine una suspensión temporal, verifica que se pueda volver a ofrecer el producto.

## Comprobar el acceso de prueba

En **Conexión Uber Eats**, el diagnóstico de la tienda de pruebas es independiente de producción. El identificador local propuesto permanece estable aunque cambie el nombre del producto. Hay que cotejar el artículo y la presentación del menú de Uber.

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
