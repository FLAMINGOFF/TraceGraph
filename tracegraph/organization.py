"""Opt-in signed enterprise login assertions. The organization's broker handles browser login."""
from datetime import datetime
import base64
import time
from . import federation
from .federation import require


def timestamp(value):
    t=datetime.fromisoformat(value)
    require(t.utcoffset() is not None)
    return t.timestamp()


def oidc(value,cfg,pin,nonce):
    """Pinned issuer, one relying party, fresh nonce and mTLS confirmation."""
    import jwt
    from jwt.utils import base64url_encode
    claims=jwt.decode(value,federation._local(cfg["key"]),algorithms=["RS256"],
                      issuer=cfg["issuer"],audience=cfg["audience"],subject=cfg["subject"],
                      options={"require":["exp","sub","aud","iss","iat","amr","cnf","nonce"],
                               "strict_aud":True})
    require(claims["nonce"]==nonce and isinstance(claims["amr"],list) and "mfa" in claims["amr"])
    require(claims.get("azp",cfg["audience"])==cfg["audience"])
    require(claims["cnf"]["x5t#S256"]==base64url_encode(bytes.fromhex(pin)).decode())
    require(0 < claims["exp"]-claims["iat"] <= 600)
    return claims["exp"]


def saml(value,cfg,pin,nonce):
    """Single directly signed SAML 2.0 assertion from a configured broker, no enveloping response."""
    from signxml import XMLVerifier,SignatureConfiguration
    raw=base64.b64decode(value,validate=True)
    require(len(raw)<=24000 and b"<!" not in raw)
    ns="{urn:oasis:names:tc:SAML:2.0:assertion}"
    xml=XMLVerifier().verify(raw,x509_cert=federation._local(cfg["key"]),
        expect_config=SignatureConfiguration(location="./",expect_references=1),id_attribute="ID").signed_xml
    require(xml.tag==ns+"Assertion" and xml.get("Version")=="2.0" and xml.get("ID"))
    def child(x,k):
        rows=x.findall(ns+k)
        require(len(rows)==1)
        return rows[0]
    require(child(xml,"Issuer").text==cfg["issuer"])
    subject=child(xml,"Subject")
    require(child(subject,"NameID").text==cfg["subject"])
    confirmation=child(subject,"SubjectConfirmation")
    require(confirmation.get("Method")=="urn:oasis:names:tc:SAML:2.0:cm:bearer")
    dest=child(confirmation,"SubjectConfirmationData")
    require(dest.get("Recipient")==cfg["recipient"] and dest.get("InResponseTo")==nonce)
    conditions=child(xml,"Conditions")
    require(len(conditions)==1)
    require(child(child(conditions,"AudienceRestriction"),"Audience").text==cfg["audience"])
    begin=timestamp(conditions.get("NotBefore"))
    expires=min(timestamp(conditions.get("NotOnOrAfter")),timestamp(dest.get("NotOnOrAfter")))
    now=time.time()
    require(begin<=now<expires<=begin+600 and now-600<=timestamp(xml.get("IssueInstant"))<=now)
    statement=child(xml,"AuthnStatement")
    require(child(child(statement,"AuthnContext"),"AuthnContextClassRef").text==cfg["mfa_context"])
    attrs=child(xml,"AttributeStatement")
    bindings=[child(a,"AttributeValue").text for a in attrs.findall(ns+"Attribute")
              if a.get("Name")=="urn:tracegraph:client-certificate-sha256"]
    require(bindings==[pin])
    return expires


def confirm(value,cfg,pin,nonce):
    try:
        require(isinstance(value,str) and 0<len(value)<=32768 and isinstance(nonce,str) and len(nonce)>=24)
        return {"oidc":oidc,"saml":saml}[cfg["provider"]](value,cfg,pin,nonce)
    except Exception:
        raise ValueError("NOT_AUTHORIZED") from None
