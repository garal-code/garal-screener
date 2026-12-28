# Autenticación y firma de los tokens de sesión

La sesión vive en la cookie `access_token` (httpOnly, `SameSite=Lax`, `Secure` fuera de `ENV=local`, 7 días). Su valor es un JWT con los claims `sub` (id del usuario), `iat` y `exp`. Código: `app/auth/security.py` (firma y verificación) y `app/auth/router.py` (cookie).

## Firma asimétrica (EdDSA, Ed25519)

- El screener firma los tokens con una **clave privada Ed25519** (`JWT_PRIVATE_KEY`) y verifica los suyos con la clave pública derivada de ella.
- garal-analyst solo recibe la **clave pública**: puede verificar un token, pero no puede emitirlo. Si se filtra algo de analyst, nadie puede fabricar sesiones con ello.
- Solo se acepta el algoritmo `EdDSA`. Un token HS256 (incluidos los emitidos antes de este cambio), uno sin firmar (`alg: none`) o uno firmado con otra clave devuelve `401`.

## Variables de entorno

| Variable | Obligatoria | Valor |
|---|---|---|
| `JWT_PRIVATE_KEY` | Sí, en todos los entornos (también en local) | Clave privada Ed25519 en PEM (PKCS8), multilínea: `-----BEGIN PRIVATE KEY-----` ... `-----END PRIVATE KEY-----` |
| `API_KEYS_ENCRYPTION_KEY` | Sí, en todos los entornos (también en local) | Clave Fernet que cifra las claves de API de los usuarios. Ver [claves-api.md](claves-api.md). |
| `INTERNAL_SERVICE_SECRET` | Sí, en todos los entornos (también en local) | Secreto compartido con garal-analyst para la ruta interna de claves de API. Ver [claves-api.md](claves-api.md). |
| `ENV` | No | Solo `local` (exacto, en minúsculas) activa lo propio de desarrollo: cookie sin `Secure` (http) y el enlace de restablecimiento de contraseña en el log. Sin `ENV`, o con cualquier otro valor, se trata como entorno desplegado. |

No hay clave por defecto: si `JWT_PRIVATE_KEY` falta, está vacía o no es una clave privada Ed25519 en PEM, la aplicación no arranca y lanza un `RuntimeError` que lo dice (el mensaje nunca incluye el valor).

`JWT_SECRET_KEY` ya no se usa: se puede borrar de Railway y de los `.env` locales. Los tokens de restablecimiento de contraseña no dependían de ella (son aleatorios y se guardan como hash SHA-256).

En un `.env` local la clave multilínea va entre comillas dobles:

```
ENV=local
JWT_PRIVATE_KEY="-----BEGIN PRIVATE KEY-----
...
-----END PRIVATE KEY-----"
API_KEYS_ENCRYPTION_KEY=...
INTERNAL_SERVICE_SECRET=...
```

## Token de sesión reenviado por garal-analyst

Las rutas internas (`/api/v1/internal/...`) no leen la cookie: reciben el mismo token como `Authorization: Bearer <token>` (`get_current_user_from_bearer_token`), lo verifican igual que la cookie y además exigen `X-Internal-Service-Secret`. Detalle en [claves-api.md](claves-api.md).

## Generar un par de claves

```
.venv/bin/python scripts/generate_jwt_key_pair.py
```

Imprime la clave privada (para `JWT_PRIVATE_KEY` del screener) y la pública (para `JWT_PUBLIC_KEY` de garal-analyst). Genera un par distinto para cada entorno (local, develop, producción) y **no lo subas nunca al repositorio** (el CI pasa TruffleHog). Los tests generan su propio par al arrancar (`tests/conftest.py`).

## Despliegue del cambio

1. Generar un par para el entorno y poner la privada en `JWT_PRIVATE_KEY` del servicio del screener en Railway (y la pública en `JWT_PUBLIC_KEY` de garal-analyst) antes de desplegar; sin ella el servicio no arranca.
2. Poner `ENV=local` en los `.env` de desarrollo: un `ENV` sin definir ya no cuenta como local, y sin él la cookie se marca `Secure` y no viaja por http.
3. Tras el despliegue, las cookies HS256 existentes dejan de ser válidas: cada usuario recibe `401` y tiene que volver a iniciar sesión. No se pierde ningún dato.
