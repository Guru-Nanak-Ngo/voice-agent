"""Minimal SIP message model for SIP over WebSocket (RFC 3261 + RFC 7118).

Only what Vinita's user agent needs: parse requests/responses, build them, and answer
digest challenges (RFC 2617/7616 MD5, qop=auth) the way Asterisk issues them.
"""

import hashlib
import re
import secrets
from dataclasses import dataclass, field

CRLF = "\r\n"
# Compact header forms (RFC 3261 §7.3.3) that Asterisk or proxies may send.
_COMPACT = {
    "v": "via",
    "f": "from",
    "t": "to",
    "i": "call-id",
    "m": "contact",
    "l": "content-length",
    "c": "content-type",
    "k": "supported",
    "s": "subject",
    "e": "content-encoding",
}


@dataclass
class SipMessage:
    start_line: str
    headers: list[tuple[str, str]] = field(default_factory=list)  # (Name, value), order kept
    body: str = ""

    # --- start line ---------------------------------------------------
    @property
    def is_response(self) -> bool:
        return self.start_line.startswith("SIP/2.0 ")

    @property
    def method(self) -> str:
        """Request method, or the CSeq method for a response."""
        if self.is_response:
            return self.header("CSeq", "").split()[-1].upper()
        return self.start_line.split()[0].upper()

    @property
    def status(self) -> int:
        return int(self.start_line.split()[1]) if self.is_response else 0

    @property
    def reason(self) -> str:
        return self.start_line.split(" ", 2)[2] if self.is_response else ""

    @property
    def request_uri(self) -> str:
        return self.start_line.split()[1]

    # --- headers ------------------------------------------------------
    def header(self, name: str, default: str | None = None) -> str | None:
        n = name.lower()
        for k, v in self.headers:
            if k.lower() == n:
                return v
        return default

    def headers_named(self, name: str) -> list[str]:
        n = name.lower()
        return [v for k, v in self.headers if k.lower() == n]

    def set(self, name: str, value: str) -> "SipMessage":
        n = name.lower()
        self.headers = [(k, v) for k, v in self.headers if k.lower() != n] + [(name, value)]
        return self

    @property
    def call_id(self) -> str:
        return self.header("Call-ID", "")

    @property
    def cseq(self) -> int:
        return int(self.header("CSeq", "0").split()[0])

    def tag(self, which: str) -> str | None:
        m = re.search(r";\s*tag=([^;>\s]+)", self.header(which, "") or "")
        return m.group(1) if m else None

    # --- wire format --------------------------------------------------
    def serialize(self) -> str:
        body = self.body or ""
        lines = [self.start_line]
        lines += [f"{k}: {v}" for k, v in self.headers if k.lower() != "content-length"]
        lines.append(f"Content-Length: {len(body.encode())}")
        return CRLF.join(lines) + CRLF + CRLF + body

    @classmethod
    def parse(cls, raw: str) -> "SipMessage":
        head, _, body = raw.partition(CRLF + CRLF)
        lines = head.split(CRLF)
        headers: list[tuple[str, str]] = []
        for line in lines[1:]:
            if line[:1] in (" ", "\t") and headers:  # folded continuation
                k, v = headers[-1]
                headers[-1] = (k, v + " " + line.strip())
                continue
            k, _, v = line.partition(":")
            k = k.strip()
            headers.append((_COMPACT.get(k.lower(), k) if len(k) == 1 else k, v.strip()))
        return cls(start_line=lines[0].strip(), headers=headers, body=body)


def new_tag() -> str:
    return secrets.token_hex(5)


def new_branch() -> str:
    return "z9hG4bK" + secrets.token_hex(8)


def new_call_id() -> str:
    return secrets.token_hex(12)


def uri_user(value: str) -> str | None:
    """'"Bob" <sip:0712345678@pbx;x=y>;tag=1' -> '0712345678'."""
    m = re.search(r"sips?:([^@;>]+)@", value or "")
    return m.group(1) if m else None


def response_to(
    req: SipMessage,
    status: int,
    reason: str,
    *,
    to_tag: str | None = None,
    extra: list[tuple[str, str]] | None = None,
    body: str = "",
) -> SipMessage:
    """Build a response copying Via/From/To/Call-ID/CSeq from the request (RFC 3261 §8.2.6)."""
    headers = [("Via", v) for v in req.headers_named("Via")]
    to = req.header("To", "")
    if to_tag and ";tag=" not in to:
        to = f"{to};tag={to_tag}"
    headers += [
        ("From", req.header("From", "")),
        ("To", to),
        ("Call-ID", req.call_id),
        ("CSeq", req.header("CSeq", "")),
    ]
    headers += extra or []
    return SipMessage(f"SIP/2.0 {status} {reason}", headers, body)


def _md5(s: str) -> str:
    return hashlib.md5(s.encode()).hexdigest()


def parse_challenge(value: str) -> dict[str, str]:
    """Params of a 'Digest realm="x",nonce="y",qop="auth"' challenge."""
    return {k.lower(): v for k, v in re.findall(r'(\w+)\s*=\s*"?([^",]*)"?', value.removeprefix("Digest").strip())}


def digest_authorization(
    *,
    challenge: dict[str, str],
    method: str,
    uri: str,
    username: str,
    password: str,
    nc: int = 1,
    cnonce: str | None = None,
) -> str:
    """Authorization header value for an MD5 digest challenge (with or without qop=auth)."""
    algorithm = challenge.get("algorithm", "MD5")
    if algorithm.upper() not in ("MD5", ""):
        raise ValueError(f"unsupported digest algorithm {algorithm}")
    realm, nonce = challenge["realm"], challenge["nonce"]
    ha1, ha2 = _md5(f"{username}:{realm}:{password}"), _md5(f"{method}:{uri}")
    parts = [f'username="{username}"', f'realm="{realm}"', f'nonce="{nonce}"', f'uri="{uri}"', "algorithm=MD5"]
    if "auth" in [q.strip() for q in challenge.get("qop", "").split(",")]:
        cnonce = cnonce or secrets.token_hex(8)
        ncs = f"{nc:08x}"
        parts += [
            f'response="{_md5(f"{ha1}:{nonce}:{ncs}:{cnonce}:auth:{ha2}")}"',
            "qop=auth",
            f"nc={ncs}",
            f'cnonce="{cnonce}"',
        ]
    else:
        parts.append(f'response="{_md5(f"{ha1}:{nonce}:{ha2}")}"')
    if "opaque" in challenge:
        parts.append(f'opaque="{challenge["opaque"]}"')
    return "Digest " + ", ".join(parts)
