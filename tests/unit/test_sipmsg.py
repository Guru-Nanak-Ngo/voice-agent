from voice_agent.telephony.phone import normalize_ke_mobile
from voice_agent.telephony.sipmsg import SipMessage, digest_authorization, parse_challenge, response_to, uri_user

INVITE = (
    "INVITE sip:100101@x.invalid;transport=ws SIP/2.0\r\n"
    "Via: SIP/2.0/WSS 10.0.0.1:8089;branch=z9hG4bKabc;rport\r\n"
    "Via: SIP/2.0/UDP 10.0.0.2;branch=z9hG4bKdef\r\n"
    'f: "Amina" <sip:0712000003@api.techlup.co.ke>;tag=as123\r\n'
    "To: <sip:100101@api.techlup.co.ke>\r\n"
    "i: call-1@pbx\r\n"
    "CSeq: 102 INVITE\r\n"
    "Contact: <sip:0712000003@10.0.0.1:8089;transport=ws>\r\n"
    "Content-Type: application/sdp\r\n"
    "Content-Length: 9\r\n\r\n"
    "v=0\r\no=x\r\n"
)


def test_parse_request_with_compact_headers():
    msg = SipMessage.parse(INVITE)
    assert not msg.is_response and msg.method == "INVITE" and msg.call_id == "call-1@pbx" and msg.cseq == 102
    assert msg.tag("From") == "as123" and uri_user(msg.header("From")) == "0712000003"
    assert len(msg.headers_named("Via")) == 2 and msg.body == "v=0\r\no=x\r\n"


def test_response_copies_transaction_headers_and_adds_to_tag():
    resp = response_to(SipMessage.parse(INVITE), 200, "OK", to_tag="mytag", body="v=0\r\n")
    wire = resp.serialize()
    assert wire.startswith("SIP/2.0 200 OK\r\n")
    again = SipMessage.parse(wire)
    assert again.headers_named("Via") == SipMessage.parse(INVITE).headers_named("Via")
    assert again.tag("To") == "mytag" and again.method == "INVITE" and again.header("Content-Length") == "5"


def test_digest_matches_rfc2617_example():
    ch = parse_challenge(
        'Digest realm="testrealm@host.com", qop="auth,auth-int", '
        'nonce="dcd98b7102dd2f0e8b11d0f600bfb0c093", opaque="5ccc069c403ebaf9f0171e9517f40e41"'
    )
    auth = digest_authorization(challenge=ch, method="GET", uri="/dir/index.html", username="Mufasa",
                                password="Circle Of Life", cnonce="0a4f113b")  # fmt: skip
    assert 'response="6629fae49393a05397450978507c4ef1"' in auth and 'opaque="5ccc069c403ebaf9f0171e9517f40e41"' in auth


def test_kenyan_mobile_normalisation():
    for raw in ("0712 345 678", "254712345678", "+254712345678", "712345678", "0112-345-678"):
        assert normalize_ke_mobile(raw) in ("+254712345678", "+254112345678")
    assert normalize_ke_mobile("1002") is None and normalize_ke_mobile("+14155550100") is None
