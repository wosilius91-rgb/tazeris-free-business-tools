"""Real WebAuthn signature checks with a software authenticator; isolated test DB only."""
import hashlib
import http.client
import json
import os
import secrets
import threading
import unittest
from urllib.parse import urlparse
from unittest.mock import patch

import cbor2
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from webauthn.helpers.exceptions import WebAuthnException

import auto_parts_passkeys as passkeys
import auto_parts_auth as auth
import auto_parts_api as api

class ChallengeTests(unittest.TestCase):
    def test_signed_challenge_is_bound_to_purpose_session_and_expiry(self):
        with patch.dict(os.environ, {"AUTO_PARTS_SESSION_SECRET": "x"*48}):
            challenge, token = passkeys.challenge_token("register", "session-a")
            self.assertEqual(passkeys.verify_token(token, "register", "session-a"), challenge)
            for purpose, binding in (("authenticate", ""), ("register", "session-b")):
                with self.assertRaises(ValueError):
                    passkeys.verify_token(token, purpose, binding)
            with self.assertRaises(ValueError):
                passkeys.verify_token(token+"x", "register", "session-a")
            with patch.object(passkeys.time, "time", return_value=passkeys.time.time()+301):
                with self.assertRaises(ValueError):
                    passkeys.verify_token(token, "register", "session-a")

@unittest.skipUnless(os.environ.get("AUTO_PARTS_TEST_DATABASE_URL"), "isolated test database required")
class PasskeyHTTPTests(unittest.TestCase):
    def test_registration_login_replay_and_authorization(self):
        from auto_parts_server import Handler, ThreadingHTTPServer
        url = os.environ["AUTO_PARTS_TEST_DATABASE_URL"]
        self.assertIn(urlparse(url).hostname, ("127.0.0.1","localhost"))
        self.assertEqual(urlparse(url).path, "/auto_parts_test")
        secret = {"AUTO_PARTS_DATABASE_URL":url, "AUTO_PARTS_SESSION_SECRET":"p"*48}
        with patch.dict(os.environ,secret):
            server = ThreadingHTTPServer(("127.0.0.1",0), Handler)
            threading.Thread(target=server.serve_forever,daemon=True).start()
            try:
                def call(path, data=None, cookie="", origin=passkeys.ORIGIN):
                    headers={}
                    if cookie: headers["Cookie"]=cookie
                    if data is not None:
                        headers.update({"Content-Type":"application/json","Origin":origin})
                    client=http.client.HTTPConnection("127.0.0.1",server.server_port,timeout=20)
                    try:
                        client.request("GET" if data is None else "POST",path,
                            None if data is None else json.dumps(data),headers)
                        r=client.getresponse()
                        return r.status,json.loads(r.read()),r.getheader("Set-Cookie")
                    finally:
                        client.close()
                def ok(path,data=None,cookie=""):
                    status,obj,header=call(path,data,cookie)
                    self.assertEqual(status,200,(path,obj))
                    return obj,header
                self.assertEqual(call("/api/passkey/register/options",{})[0],401)
                self.assertEqual(call("/api/passkey/register/verify",{})[0],401)
                self.assertEqual(call("/api/passkey/login/options",{},origin="https://invalid.example")[0],403)
                # Existing authenticated administrator enrolls a synthetic key.
                session=auth.issue_session()
                api.register_session(session)
                cookie="auto_parts_session="+session
                reg,_=ok("/api/passkey/register/options",{},cookie)
                self.assertEqual(reg["options"]["authenticatorSelection"]["userVerification"],"required")
                key=ec.generate_private_key(ec.SECP256R1())
                pub=key.public_key().public_numbers()
                cose=cbor2.dumps({1:2,3:-7,-1:1,-2:pub.x.to_bytes(32,"big"),-3:pub.y.to_bytes(32,"big")})
                cid=secrets.token_bytes(32)
                b64=passkeys.b64
                rp_hash=hashlib.sha256(passkeys.RP_ID.encode()).digest()
                def client_data(kind,challenge,origin=passkeys.ORIGIN):
                    return json.dumps({"type":kind,"challenge":challenge,"origin":origin,"crossOrigin":False}).encode()
                registration_auth=rp_hash+bytes([0x45])+bytes(4)+bytes(16)+len(cid).to_bytes(2,"big")+cid+cose
                attestation=cbor2.dumps({"fmt":"none","attStmt":{},"authData":registration_auth})
                base={"id":b64(cid),"rawId":b64(cid),"type":"public-key","clientExtensionResults":{}}
                registration={"token":reg["token"],"credential":dict(base,response={
                    "clientDataJSON":b64(client_data("webauthn.create",reg["options"]["challenge"])),
                    "attestationObject":b64(attestation),"transports":["internal"]})}
                ok("/api/passkey/register/verify",registration,cookie)
                self.assertEqual(call("/api/passkey/register/verify",registration,cookie)[0],400)
                ok("/api/logout",{},cookie)
                self.assertFalse(ok("/api/session",cookie=cookie)[0]["admin"])
                def assertion(options,flags=0x05,origin=passkeys.ORIGIN,signer=key):
                    cd=client_data("webauthn.get",options["options"]["challenge"],origin)
                    ad=rp_hash+bytes([flags])+bytes(4)
                    signature=signer.sign(ad+hashlib.sha256(cd).digest(),ec.ECDSA(hashes.SHA256()))
                    return {"token":options["token"],"credential":dict(base,response={
                        "clientDataJSON":b64(cd),"authenticatorData":b64(ad),"signature":b64(signature),
                        "userHandle":b64(passkeys.USER_ID)})}
                options,_=ok("/api/passkey/login/options",{})
                self.assertEqual(options["options"]["userVerification"],"required")
                for bad in (assertion(options,flags=0x01),assertion(options,origin="https://invalid.example"),
                            assertion(options,signer=ec.generate_private_key(ec.SECP256R1()))):
                    with self.assertRaises((ValueError,WebAuthnException)):
                        passkeys.authenticate(bad)
                valid=assertion(options)
                _,header=ok("/api/passkey/login/verify",valid)
                self.assertIn("HttpOnly",header)
                self.assertIn("Secure",header)
                new_cookie=header.split(";",1)[0]
                self.assertTrue(ok("/api/session",cookie=new_cookie)[0]["admin"])
                self.assertEqual(call("/api/report")[0],401)
                ok("/api/logout",{},new_cookie)
                self.assertFalse(ok("/api/session",cookie=new_cookie)[0]["admin"])
                # Counter-zero synced passkeys must still reject replay.
                with self.assertRaises(ValueError):
                    passkeys.authenticate(valid)
            finally:
                server.shutdown()
                server.server_close()
