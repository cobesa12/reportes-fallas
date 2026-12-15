"""Genera las claves VAPID para Web Push. Ejecutar una sola vez."""
import base64
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

import os
if os.path.exists('vapid_private.pem') or os.path.exists('vapid_public.txt'):
    print('Ya existen claves VAPID (vapid_private.pem / vapid_public.txt).')
    print('No se generaron otras: si las cambias, todos los celulares tendrian que volver a activar las notificaciones.')
    raise SystemExit(0)

key = ec.generate_private_key(ec.SECP256R1())
with open('vapid_private.pem', 'wb') as f:
    f.write(key.private_bytes(serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
pub = key.public_key().public_bytes(serialization.Encoding.X962,
        serialization.PublicFormat.UncompressedPoint)
public_b64 = base64.urlsafe_b64encode(pub).rstrip(b'=').decode('ascii')
with open('vapid_public.txt', 'w', encoding='utf-8') as f:
    f.write(public_b64)
print('Claves VAPID creadas. La app las lee sola al arrancar.')
print('Clave pública:')
print(public_b64)
print('\nClave privada guardada en vapid_private.pem. No compartirla.')
