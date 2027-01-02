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

La página de regreso informa que la vinculación está pendiente. Descarta los
parámetros mediante un 303 a la misma ruta limpia. No inicia sesión, canjea
códigos ni conecta tiendas. Probar con `?error=access_denied` debe terminar
en la página sin parámetros. Nunca usar códigos reales para esta verificación.

Antes de habilitar la vinculación se requiere autorización independiente,
implementar y validar el estado de un solo uso ligado a la sesión, revisar los
registros del servidor y del proxy, y probar el canje con credenciales OAuth
propias. La clave de firma del webhook se reserva para validar los avisos.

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
