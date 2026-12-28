# Claves de API de los usuarios (Claude y GPT)

Cada usuario guarda en el screener su clave de Anthropic (Claude), la de OpenAI (GPT) o las dos, para que garal-analyst genere sus tarjetas con ellas (ADR 0005 de garal-analyst, T5 del rediseño de la generación de tarjetas). El screener las guarda **cifradas**; el frontend nunca vuelve a ver una clave entera, y analyst no guarda ninguna: se las pide al screener al empezar cada generación.

Código: `app/routers/user_api_keys.py` (rutas), `app/services/user_api_key_encryption.py` (cifrado), `app/auth/internal_service.py` (secreto entre servicios), `get_current_user_from_bearer_token` en `app/auth/security.py`, modelo `UserApiKey` en `app/models.py`, migración `e6a851c6d406_add_user_api_keys`.

## Tabla `user_api_keys`

| Columna | Contenido |
|---|---|
| `user_id` | FK a `users`, `ON DELETE CASCADE` (al borrar el usuario se borran sus claves) |
| `provider` | `anthropic` u `openai` (`CHECK ck_user_api_keys_provider`) |
| `encrypted_api_key` | La clave cifrada con Fernet; nunca en claro |
| `last_four_characters` | Los 4 últimos caracteres, para que el usuario sepa qué clave tiene puesta |
| `created_at`, `updated_at` | Alta y último cambio |

Una fila por usuario y proveedor (`UNIQUE uq_user_api_keys_user_provider`): guardar otra vez la clave de un proveedor la reemplaza.

## Cifrado

Fernet (paquete `cryptography`): cifrado simétrico autenticado (AES-128-CBC más HMAC-SHA256). Sin la clave maestra no se puede leer ni modificar un valor guardado sin que se note. La clave maestra es la variable `API_KEYS_ENCRYPTION_KEY`.

Si una clave guardada ya no se descifra (se cambió la clave maestra o se alteró el valor), la ruta interna responde `500` con «No se pudo descifrar la clave de API guardada», sin el valor, y escribe en el log un aviso con el `user_id` y el proveedor de esa fila (nunca la clave ni el valor cifrado). Cambiar `API_KEYS_ENCRYPTION_KEY` deja ilegibles todas las claves de ese entorno: cada usuario tiene que volver a ponerlas.

## Rutas del frontend (cookie de sesión, solo las claves propias)

| Método y ruta | Cuerpo | Respuesta |
|---|---|---|
| `GET /api/v1/users/me/api-keys` | — | `200`, una entrada por proveedor: `[{"provider": "anthropic", "is_configured": true, "last_four_characters": "ABCD"}, {"provider": "openai", "is_configured": false, "last_four_characters": null}]` |
| `PUT /api/v1/users/me/api-keys/{provider}` | `{"api_key": "..."}` | `200`, los metadatos de ese proveedor (nunca la clave). La pone o la reemplaza. |
| `DELETE /api/v1/users/me/api-keys/{provider}` | — | `204`; `404` «Clave de API no encontrada» si no había ninguna |

- Sin sesión: `401`. Un usuario nunca ve ni borra las claves de otro: para él no existen (`404` al borrar).
- `provider` distinto de `anthropic` u `openai`: `422`.
- `api_key`: se quitan los espacios y saltos de línea de los extremos; entre 8 y 1000 caracteres (con menos de 8, los 4 últimos serían media clave). Fuera de ese rango: `422`.
- Los `422` de estas rutas (y de la interna) **no devuelven lo enviado**: se quitan `input` y `ctx` de cada error (`hide_submitted_values_in_validation_errors` en `main.py`). Así una clave mal escrita, o enviada con otro nombre de campo, no vuelve en la respuesta. El resto de rutas mantienen el `422` normal de FastAPI.
- La clave solo viaja en el cuerpo, nunca en la URL, y ninguna ruta la escribe en el log.

## Ruta interna para garal-analyst

`GET /api/v1/internal/users/me/api-keys` necesita **las dos** credenciales:

1. `X-Internal-Service-Secret: <INTERNAL_SERVICE_SECRET>`, el secreto que solo comparten analyst y el screener. Se compara en tiempo constante (`hmac.compare_digest`). Falta o no coincide: `403` «Invalid internal service secret». Se comprueba antes que el token.
2. `Authorization: Bearer <token de sesión del usuario>`: el valor de la cookie `access_token` que analyst recibe del frontend y reenvía. Se verifica igual que la cookie (EdDSA, caducidad, usuario existente). Falta, otro esquema o token inválido: `401`. La cookie sola no sirve: esta ruta no la lee.

Responde `200` con las claves en claro del usuario del token (solo de ese usuario), `null` las que no tenga, y la cabecera `Cache-Control: no-store`:

```json
{"anthropic_api_key": "sk-ant-...", "openai_api_key": null}
```

## Variables de entorno

| Variable | Obligatoria | Valor |
|---|---|---|
| `API_KEYS_ENCRYPTION_KEY` | Sí, en todos los entornos (también en local) | Clave Fernet: 32 bytes aleatorios en base64 url-safe (44 caracteres) |
| `INTERNAL_SERVICE_SECRET` | Sí, en todos los entornos (también en local) | Secreto aleatorio compartido con garal-analyst (su variable del mismo nombre) |

No hay valores por defecto: si `API_KEYS_ENCRYPTION_KEY` falta, está vacía o no es una clave Fernet válida, o si `INTERNAL_SERVICE_SECRET` falta, está vacía o empieza o acaba con espacios, tabuladores o saltos de línea (casi siempre un salto de línea pegado sin querer), la aplicación no arranca y lanza un `RuntimeError` que lo dice (el mensaje nunca incluye el valor). Los tests generan las dos al arrancar (`tests/conftest.py`).

En local se leen del `.env`: `app/__init__.py` lo carga antes de importar cualquier módulo de la aplicación, porque estos módulos leen sus variables al importarse. Las variables que ya están en el entorno tienen prioridad (en Railway no hay `.env`).

## Generar los valores

Clave maestra (`API_KEYS_ENCRYPTION_KEY`):

```
.venv/bin/python scripts/generate_api_keys_encryption_key.py
```

o, sin el script:

```
.venv/bin/python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Secreto entre servicios (`INTERNAL_SERVICE_SECRET`, el mismo valor en el screener y en analyst):

```
.venv/bin/python -c "import secrets; print(secrets.token_urlsafe(32))"
```

Genera valores distintos para cada entorno (local, develop, producción) y **no los subas nunca al repositorio** (el CI pasa TruffleHog). Guarda la clave maestra también fuera de Railway (por ejemplo en un gestor de contraseñas): si se pierde, las claves guardadas no se pueden recuperar.

## Despliegue del cambio

1. Poner `API_KEYS_ENCRYPTION_KEY` e `INTERNAL_SERVICE_SECRET` en el servicio del screener en Railway (y el mismo `INTERNAL_SERVICE_SECRET` en garal-analyst) antes de desplegar; sin ellas el servicio no arranca. Añadirlas también a los `.env` locales.
2. Al arrancar, `alembic upgrade head` crea la tabla `user_api_keys` (revisión `e6a851c6d406`, solo añade una tabla; `alembic downgrade b7e4c2a91d05` la quita).
3. Desplegar primero el screener y después garal-analyst: analyst pide las claves a la ruta interna en cada generación y, si todavía no existe, responde `503` (y registra que falta la ruta interna).
4. Quitar `ANTHROPIC_API_KEY` del servicio de garal-analyst solo cuando T5 funcione en producción: volver a una versión de analyst anterior a T5 la necesita de nuevo.
