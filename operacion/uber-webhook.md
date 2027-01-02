# Recepción de avisos de Uber Eats

La ruta `POST /api/v1/uber-eats/webhook` solo registra la recepción de un aviso.
Un HTTP 200 confirma que se guardó el identificador de evento o que ya existía.
La ruta carece de acceso a la API comercial de Uber. No vincula sucursales,
cambia su estado, descarga pedidos, acepta ventas ni publica el menú.

## Configurar antes de registrar la URL

1. Verificar que el servicio web de producción tiene su dominio HTTPS estable,
   que `/ready` responde y que Alembic creó `uber_webhook_receipts`. Conservar el
   respaldo de la aplicación previo al despliegue.
2. Guardar en el gestor de variables del servicio `UBER_EATS_PRODUCTION_CLIENT_ID`
   con el ID de la aplicación de producción y `UBER_EATS_PRODUCTION_WEBHOOK_SECRET`
   con su clave de firma HMAC. Usar una clave exclusiva de al menos 32 caracteres
   ASCII. Mantener separados los secretos de TEST, del POS y de producción.
   Nunca guardar claves en el repositorio, capturas, bitácoras o mensajes.
3. En la aplicación de producción del Developer Dashboard configurar **Primary
   Webhook** con el dominio HTTPS del servicio y la ruta exacta, sin barra final.
   En **Basic HMAC**, la clave debe coincidir con la configurada en el servidor.
   Verificar que persistieron la URL y el método de firma al volver a abrir
   el panel. Mantener intacta la configuración de la aplicación TEST.
4. Antes de vincular una tienda se necesita una decisión de lanzamiento
   independiente y un flujo operativo de atención de pedidos ya verificado.
   El acuse por sí solo no atiende un pedido. Dejar la tienda sin vincular
   durante la revisión técnica de la aplicación.

## Regreso de la aplicación de producción

En **Setup** de **Jacaranda POS Produccion** usar el dominio HTTPS de producción
con `/aviso-de-privacidad` en **Privacy Policy URL** y `/uber-eats/oauth/callback`
en **Redirect URIs**, sin barra final. Después de guardar, recargar y cotejar
ambas direcciones. Mantener el webhook en su campo independiente.

La página de regreso informa que la vinculación está pendiente. La configuración
predeterminada descarta cualquier parámetro con un 303 a la misma ruta limpia.
Para comprobarla usar únicamente `?error=access_denied`. El resultado esperado es
una página sin parámetros, sin canje ni apertura de sesión.

## Controles del servidor

El prefijo de las siguientes opciones es `UBER_EATS_PRODUCTION_`. La cuenta
administradora de caja puede consultar el estado en **Pedidos y menú → Conexión**.
La interfaz carece de controles para cambiar estas opciones.

| Opción | Valor inicial | Función |
| --- | --- | --- |
| `APPROVED` | `false` | Mantener así hasta verificar los permisos de producción de Uber y recibir la autorización correspondiente de Jacaranda. |
| `MODE` | `off` | Solo diagnóstico local y ensayo en memoria. Se ignoran los demás permisos de operación. |
| `STORE_ID` | Vacío | UUID de la única sucursal verificada con el comercio. Nunca usar una URL pública ni un ID de pruebas. |
| `CLIENT_SECRET` | Vacío | Secreto OAuth de la aplicación de producción en el gestor del servidor, independiente de la clave HMAC. |
| `SINCE` | `0` | Inicio autorizado en segundos Unix UTC. Cero o una fecha futura impiden atender pedidos y hacer cambios remotos. |
| `ORDERS` | `false` | Permiso específico para atender pedidos. |
| `MENU` | `false` | Permiso independiente para modificar una presentación, pausar temporalmente o terminar una pausa propia. |
| `SALES` | `false` | Requiere también `ORDERS` y confirmación de administración por pedido. |

### Etapas futuras sujetas a autorización

1. Revisar los permisos concedidos por Uber y la identidad de la aplicación y sucursal. Validar primero que el proxy y los registros descarten los parámetros de autorización. Mantener la tienda sin vincular durante esa revisión.
2. Con autorización del comercio, `authorize` permite verificar una sola cuenta. Desde caja, un administrador solicita un enlace de uso único válido por 90 segundos. La cookie segura del navegador y el estado duran diez minutos. Se consumen antes del canje. Solo se conserva el instante de verificación, sin token del comercio. Este proceso no provisiona una tienda.
3. El alta de la sucursal y el cambio del responsable de pedidos son pasos externos a estas rutas y requieren una decisión independiente. Acordar con Uber el procedimiento de retorno a Orders. Si se necesita un canje para el alta, iniciar un consentimiento nuevo en el flujo aprobado para ese fin.
4. En `review`, administración puede consultar y relacionar productos localmente cuando exista acceso. Verificar presentación, impuestos, precio, complementos, empaques, horarios y disponibilidad. Las relaciones empiezan vacías. No se sustituye el catálogo completo ni se publica por coincidencia de nombre.
5. Reservar `operate` para un piloto autorizado. Antes de cada escritura remota, se comprueba que la sucursal reconoce a esta aplicación como responsable habilitada. Verificar la entrega de avisos de pedido y de tienda, las alertas, el iPad en primer plano, la impresora, la respuesta ante fallas y la conciliación del primer pedido con el comercio. Si se pierde la conexión, atender en Orders y validar el último estado antes de continuar.

El piloto admite únicamente sucursales sin liberación diferida. Antes de operar se
verifica en [los datos de integración](https://developer.uber.com/docs/eats/references/api/v1/get-eats-stores-storeid-posdata)
la sucursal, `integration_enabled`, el responsable de pedidos y que
`order_release_enabled` sea falso. Si Uber todavía envía el campo antiguo
`pos_integration_enabled`, debe ser compatible con el vigente. Ante un responsable
pendiente, aceptación manual o datos contradictorios, atender en Uber Eats Orders.

La tabla `uber_pos_consent` conserva controles de un solo uso en forma de huellas.
`uber_pos_mapping` relaciona presentaciones. `uber_pos_commands` registra intentos
antes de cruzar la red. Una respuesta incierta bloquea nuevos envíos hasta
tener confirmación. Revisar en Orders cualquier caso sin confirmación verificable.
Un pedido concluido se puede registrar una sola vez como pendiente de conciliación.
Al aceptar se conserva una huella del surtido. Al marcar listo y al registrar,
las cantidades, los productos, los empaques y los datos de impuestos deben coincidir.
No se importa un cobro en efectivo, un desglose incompleto o una discrepancia de impuestos.

Para detener la operación, coordinar la atención de pedidos en Orders, cerrar los
permisos de escritura y volver a `off` en el mismo servicio. Comprobar en caja
que las tres operaciones aparecen deshabilitadas. Se conserva el receptor de
avisos. El modo local no cambia por sí solo el responsable de pedidos en Uber.
No borrar claves de idempotencia ni repetir una acción de resultado incierto.
La migración `ac51de34971b` añade tres tablas y las conserva al retroceder.

Las pruebas de `tests/test_uber_operacion.py` y `tests/test_uber_caja_frontend.py`
usan datos ficticios. La validación de concurrencia en PostgreSQL exige una base
desechable local vacía. No dirigir estas pruebas a la tienda ni a las bases reales.

## Verificar y diagnosticar

La firma se valida sobre los bytes exactos del cuerpo con HMAC SHA-256 y
`X-Uber-Signature` en hexadecimal minúsculo. No seguir la URL del recurso.
La tabla conserva los identificadores técnicos de aplicación, evento, tienda
y recurso, el tipo de evento y las horas de emisión y recepción. No guarda el
cuerpo, la firma ni datos de contacto. El límite del aviso es de 64 KiB.

| HTTP | Qué revisar |
| --- | --- |
| 200 | Acuse vacío tras guardar o identificar un reintento del mismo evento. |
| 400 | Formato, tipo, identificadores y antigüedad del aviso. La ventana admite hasta 24 horas de antigüedad y cinco minutos de adelanto. |
| 401 o 403 | Firma ausente o distinta, o ID de aplicación ajeno. |
| 409 | Se repitió un ID de evento con otra tienda, tipo o recurso. |
| 413 o 415 | Tamaño o codificación del cuerpo. |
| 503 | Comprobar entorno, clave, migración y conexión a PostgreSQL. |

Probar entregas válidas, duplicados y fallos en una base desechable con
`tests/test_uber_production_webhook.py` y `tests/test_uber_webhook_postgres.py`.
En producción una petición sin firma debe dar 401 y un objeto vacío con firma
correcta debe dar 400. Ninguna de las dos debe crear un aviso. Reservar la
confirmación de extremo a extremo para un aviso auténtico de Uber.

Si hace falta revertir el código, conservar la tabla y los acuses. La versión
previa puede ignorar la tabla y el siguiente avance de migración la reutiliza.
Si hay discrepancias de firma, revisar la clave de la aplicación correspondiente
por un canal privado. Mantener la validación HMAC durante todo el diagnóstico.
