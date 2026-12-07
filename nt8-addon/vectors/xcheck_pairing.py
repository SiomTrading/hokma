# Recomputes a pairing file written by the C# tests (vectors/pairing_from_csharp.json) with Python primitives.
# Usage: python xcheck_pairing.py pairing_from_csharp.json
import json,hashlib,hmac,sys,base64
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives import serialization as s
d=json.load(open(sys.argv[1]))
H=lambda k,*p: hmac.new(k,'\n'.join(p).encode(),hashlib.sha256).hexdigest()
hb=lambda k,*p: hmac.new(k,'\n'.join(p).encode(),hashlib.sha256).digest()
ka=ec.derive_private_key(int(d['addon_private_d_hex'],16),ec.SECP256R1()); kh=ec.derive_private_key(int(d['hokma_private_d_hex'],16),ec.SECP256R1())
raw=lambda k:k.public_key().public_bytes(s.Encoding.X962,s.PublicFormat.UncompressedPoint)
pa,ph=raw(ka),raw(kh)
assert base64.b64encode(pa).decode()==d['addon_pub_b64'] and base64.b64encode(ph).decode()==d['hokma_pub_b64']
S=hashlib.sha256(ka.exchange(ec.ECDH(),kh.public_key())).digest(); assert S.hex()==d['shared_secret_sha256_hex']
salt=('hokma-pair-v2\n'+d['nonce_a']+'\n'+pa.hex()+'\n'+ph.hex()).encode()
ck=hashlib.pbkdf2_hmac('sha256',d['code'].encode(),salt,200000,32); assert ck.hex()==d['code_key_hex']
K=hmac.new(S,ck,hashlib.sha256).digest(); assert K.hex()==d['pair_secret_k_hex']
assert H(K,'hokma-pair-h',pa.hex(),ph.hex(),d['nonce_a'])==d['confirm_h']
assert H(K,'hokma-pair-a',pa.hex(),ph.hex(),d['nonce_a'])==d['confirm_a']
pk=hb(K,'hokma-pair-key',d['mid'],d['pair_id']); assert pk.hex()==d['pair_key_hex']
assert H(pk,'hokma-auth-h',d['mid'],d['nonce_a'],d['nonce_h'])==d['proof_h']
assert H(pk,'hokma-auth-a',d['mid'],d['nonce_a'],d['nonce_h'])==d['proof_a']
assert hb(pk,'hokma-session',d['nonce_a'],d['nonce_h']).hex()==d['session_key_hex']
fp=hashlib.sha256(pa).hexdigest()[:12].upper(); assert '-'.join([fp[0:4],fp[4:8],fp[8:12]])==d['addon_fingerprint']
# A5 order: the AddOn proves first (confirm_a), Hokma answers with confirm_h only after verifying it; both use the same K
assert d['confirm_a']!=d['confirm_h']
print('python recomputes the C# pairing file: OK (code %s, fingerprint %s)'%(d['code'],d['addon_fingerprint']))
