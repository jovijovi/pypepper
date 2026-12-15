import json

import pytest

from pypepper.common.security.crypto.elliptic.algorithm import HashAlgorithmName
from pypepper.common.security.crypto.elliptic.ecdsa import ecdsa
from pypepper.event import event

mock_event_id = 'e3e5866b-79ae-4cd0-8a84-31bcb5ec5b27'
mock_event_namespace = 'foo'
mock_event_version = '3'
mock_event_request_id = 'f74fb3a2-0b8d-4660-a717-d3859fb015f3'
mock_event_sender = 'Johnson'
mock_event_flow = 'EventFlowGoHome'
mock_event_name = 'OpenDoor'
mock_event_src = 'Closed'
mock_event_payload_1 = {
    "category": "test_category_1",
    "id": "5c196092-0133-461c-aa44-ea70909f9291",
    "digest": b"digest_1_bytes",
    "raw": b"raw_1_bytes"
}
mock_event_payload_2 = {
    "category": "test_category_2",
    "id": "6d5db04b-48ea-444d-bfae-5482dba3a75b",
    "digest": b"digest_2_bytes",
    "raw": b"raw_2_bytes"
}
mock_event_payload_hash_hex = '9719db8ddcd0062ead930fe1226ca4ffe9e0d2cebec148e99166e47b443689d4'


def test_new_event():
    evt1 = event.new()
    evt2 = event.new()
    evt3 = event.new()
    print("New event1=", evt1)
    print("New event2=", evt2)
    print("New event3=", evt3)
    assert evt1.data.header.id != evt2.data.header.id != evt3.data.header.id


def test_set_event_id():
    evt = event.new()
    evt.set_event_id(mock_event_id)
    print("EventID=", evt.data.header.id)
    assert evt.data.header.id == mock_event_id


def test_set_event_namespace():
    evt = event.new()
    evt.set_event_namespace(mock_event_namespace)
    print("EventNamespace=", evt.data.header.namespace)
    assert evt.data.header.namespace == mock_event_namespace


def test_set_event_version():
    evt = event.new()
    evt.set_event_version(mock_event_version)
    print("EventVersion=", evt.data.header.version)
    assert evt.data.header.version == mock_event_version


def test_set_event_request_id():
    evt = event.new()
    evt.set_request_id(mock_event_request_id)
    print("EventRequestID=", evt.data.header.request_id)
    assert evt.data.header.request_id == mock_event_request_id


def test_set_event_sender():
    evt = event.new()
    evt.set_sender(mock_event_sender)
    print("EventSender=", evt.data.header.sender)
    assert evt.data.header.sender == mock_event_sender


def test_set_flow():
    evt = event.new()
    evt.set_flow(mock_event_flow)
    print("EventFlow=", evt.data.flow)
    assert evt.data.flow == mock_event_flow


def test_set_name():
    evt = event.new()
    evt.set_name(mock_event_name)
    print("EventName=", evt.data.name)
    assert evt.data.name == mock_event_name


def test_set_src():
    evt = event.new()
    evt.set_src(mock_event_src)
    print("EventSourceState=", evt.data.src)
    assert evt.data.src == mock_event_src


def test_set_payload():
    evt = event.new()

    payload = event.Payload(mock_event_payload_1)
    payload_id = payload.id
    digest = payload.digest
    print("Payload1's ID=", payload_id)
    print("Payload1's digest=", digest)

    evt.set_payload(payload)
    print("Payload1=", evt.data.payload)
    assert evt.data.payload.id == mock_event_payload_1.get("id")

    evt.set_payload(event.Payload(mock_event_payload_2))
    print("Payload2=", evt.data.payload)
    assert evt.data.payload.id == mock_event_payload_2.get("id")


def test_add_payload():
    evt = event.new()
    evt.add_payload(
        category="test_category_3",
        payload_id="82956bfd-b367-411d-a474-a9d8f3c9dde5",
        raw=b"raw_3_bytes",
        hash_alg="SHA256",
    )

    print("PayloadID=", evt.data.payload.id)
    print("Payload's digest=", evt.data.payload.digest.hex())
    print("Payload=", evt.data.payload)

    assert evt.data.payload.id == "82956bfd-b367-411d-a474-a9d8f3c9dde5"
    assert evt.data.payload.digest.hex() == mock_event_payload_hash_hex


def test_add_invalid_payload():
    evt = event.new()

    with pytest.raises(ValueError, match="payload ID is empty"):
        evt.add_payload(
            payload_id='',
            category='test_category',
            raw=b"raw_bytes",
            hash_alg="SHA256",
        )

    with pytest.raises(ValueError, match="category is empty"):
        evt.add_payload(
            payload_id='6829a99a-60b0-4e9d-b04c-9c532a3bae40',
            category='',
            raw=b"raw_bytes",
            hash_alg="SHA256",
        )

    with pytest.raises(ValueError, match="payload raw is empty"):
        evt.add_payload(
            payload_id='6829a99a-60b0-4e9d-b04c-9c532a3bae40',
            category='test_category',
            raw=bytes(),
            hash_alg="SHA256",
        )


def test_add_payload_validation_survives_python_optimize():
    from tests.support.optimize import assert_valueerror_under_optimize

    assert_valueerror_under_optimize(
        "from pypepper.event import event; event.new().add_payload('', 'c', b'x', 'SHA256')",
        "payload ID is empty",
    )
    assert_valueerror_under_optimize(
        "from pypepper.event import event; event.new().add_payload('id', '', b'x', 'SHA256')",
        "category is empty",
    )
    assert_valueerror_under_optimize(
        "from pypepper.event import event; event.new().add_payload('id', 'c', b'', 'SHA256')",
        "payload raw is empty",
    )


def test_event_sign_verify():
    evt = event.new()

    evt.set_event_namespace('namespace')
    evt.set_request_id('dd683066-e68d-4d7b-92f0-64c772403e45')
    evt.set_sender('sender')
    evt.add_payload(
        payload_id='009888ce-4fa8-4ece-9783-f13fe6bc720e',
        category='TestCategory',
        raw=b'Hello, world!',
    )
    print("Event=", evt)

    # Get private/public key (PEM)
    private_key = ecdsa.new_key_pair()
    private_key_pem = ecdsa.get_private_key_pem(private_key)
    public_key_pem = ecdsa.get_public_key_pem(private_key)

    sig = evt.sign(private_key_pem, HashAlgorithmName.SHA256)
    print("Signature=", sig.hex())

    result = evt.verify(public_key_pem, HashAlgorithmName.SHA256)
    print("Verify result=", result)

    assert result is True

    marshaled = evt.marshal()
    payload = json.loads(marshaled)
    assert 'data' in payload
    assert payload['data']['payload']['category'] == 'TestCategory'
    assert payload['signature'] is not None
    assert isinstance(payload['signature'], str)


def test_event_unmarshal_roundtrip_and_verify():
    evt = event.new(name='OrderCreated', src='Checkout')
    evt.set_event_id(mock_event_id)
    evt.set_event_namespace(mock_event_namespace)
    evt.set_event_version(mock_event_version)
    evt.set_request_id(mock_event_request_id)
    evt.set_sender(mock_event_sender)
    evt.set_flow(mock_event_flow)
    evt.add_payload(
        payload_id='009888ce-4fa8-4ece-9783-f13fe6bc720e',
        category='TestCategory',
        raw=b'Hello, world!',
        hash_alg=HashAlgorithmName.SHA256,
    )

    private_key = ecdsa.new_key_pair()
    private_pem = ecdsa.get_private_key_pem(private_key)
    public_pem = ecdsa.get_public_key_pem(private_key)
    sig = evt.sign(private_pem, HashAlgorithmName.SHA256)

    marshaled = evt.marshal()
    for wire in (marshaled, marshaled.encode('utf-8')):
        restored = event.unmarshal(wire)
        assert restored.data.flow == mock_event_flow
        assert restored.data.name == 'OrderCreated'
        assert restored.data.src == 'Checkout'
        assert restored.data.header.id == mock_event_id
        assert restored.data.header.namespace == mock_event_namespace
        assert restored.data.header.version == mock_event_version
        assert restored.data.header.request_id == mock_event_request_id
        assert restored.data.header.sender == mock_event_sender
        assert restored.data.header.timestamp == evt.data.header.timestamp
        assert restored.data.payload.id == '009888ce-4fa8-4ece-9783-f13fe6bc720e'
        assert restored.data.payload.category == 'TestCategory'
        assert restored.data.payload.raw == b'Hello, world!'
        assert restored.data.payload.digest == evt.data.payload.digest
        assert restored.signature == sig
        assert restored.verify(public_pem, HashAlgorithmName.SHA256) is True

    # Tampering with marshaled data invalidates signature verification.
    tampered = json.loads(marshaled)
    tampered['data']['name'] = 'OrderTampered'
    restored_tampered = event.Event.unmarshal(json.dumps(tampered))
    assert restored_tampered.verify(public_pem, HashAlgorithmName.SHA256) is False


def test_event_unmarshal_unsigned_with_null_optional_fields():
    evt = event.new(name='Ping')
    evt.data.header.request_id = None
    restored = event.unmarshal(evt.marshal())
    assert restored.signature is None
    assert restored.data.header.request_id is None
    assert restored.data.payload.raw is None
    assert restored.data.payload.digest is None


def _make_envelope(
    *,
    header_overrides: dict | None = None,
    payload_overrides: dict | None = None,
    data_overrides: dict | None = None,
    envelope_overrides: dict | None = None,
    drop_header_keys: tuple[str, ...] = (),
    drop_payload_keys: tuple[str, ...] = (),
    drop_envelope_keys: tuple[str, ...] = (),
) -> str:
    header: dict = {
        'id': '1',
        'namespace': '',
        'timestamp': '2026-01-01T00:00:00.000+00:00',
        'version': '1',
        'request_id': '',
        'sender': '',
    }
    if header_overrides:
        header.update(header_overrides)
    for k in drop_header_keys:
        header.pop(k, None)

    payload: dict = {'id': '', 'category': '', 'digest': None, 'raw': None}
    if payload_overrides:
        payload.update(payload_overrides)
    for k in drop_payload_keys:
        payload.pop(k, None)

    data: dict = {'flow': '', 'name': '', 'src': '', 'header': header, 'payload': payload}
    if data_overrides:
        data.update(data_overrides)

    envelope: dict = {'data': data, 'signature': None}
    if envelope_overrides:
        envelope.update(envelope_overrides)
    for k in drop_envelope_keys:
        envelope.pop(k, None)
    return json.dumps(envelope)


def test_package_level_unmarshal_export():
    from pypepper.event import unmarshal as pkg_unmarshal

    evt = event.new(name='ExportCheck')
    restored = pkg_unmarshal(evt.marshal())
    assert restored.data.name == 'ExportCheck'


@pytest.mark.parametrize(
    'bad_input',
    [
        123,
        b'\xff\xfe',
        '{not-json',
        '[]',
        '{}',
        '{"data": "bad", "signature": null}',
        _make_envelope(data_overrides={'header': 'bad'}),
        _make_envelope(data_overrides={'payload': 'bad'}),
        _make_envelope(header_overrides={'id': 1}),
        _make_envelope(header_overrides={'request_id': 99}),
        _make_envelope(drop_header_keys=('id',)),
        _make_envelope(drop_header_keys=('request_id',)),
        _make_envelope(header_overrides={'extra': 'x'}),
        _make_envelope(drop_payload_keys=('raw',)),
        _make_envelope(payload_overrides={'extra': 'x'}),
        _make_envelope(payload_overrides={'digest': '!!!not-b64!!!'}),
        _make_envelope(payload_overrides={'raw': '!!!not-b64!!!'}),
        _make_envelope(payload_overrides={'raw': 123}),
        _make_envelope(envelope_overrides={'signature': ''}),
        _make_envelope(envelope_overrides={'signature': '!!!not-b64!!!'}),
        _make_envelope(envelope_overrides={'signature': 123}),
        _make_envelope(drop_envelope_keys=('signature',)),
        _make_envelope(envelope_overrides={'extra': 'x'}),
        _make_envelope(data_overrides={'extra': 'x'}),
    ],
)
def test_event_unmarshal_rejects_malformed_input(bad_input):
    with pytest.raises(ValueError):
        event.unmarshal(bad_input)


def test_event_classes_use_slots_and_reject_unknown_payload_keys():
    evt = event.new()
    for obj in (evt, evt.data, evt.data.header, evt.data.payload):
        assert not hasattr(obj, '__dict__')

    with pytest.raises(AttributeError):
        evt.extra_attr = 1  # type: ignore[attr-defined]

    with pytest.raises(ValueError, match='unknown payload field'):
        event.Payload({'id': 'p1', 'unexpected': 'boom'})


def test_add_payload_clears_stale_digest_when_hash_alg_omitted():
    evt = event.new(name='ResetDigest')
    evt.add_payload('p1', 'cat', b'first', hash_alg='SHA256')
    assert evt.data.payload.digest is not None

    evt.add_payload('p2', 'cat', b'second', hash_alg=None)
    assert evt.data.payload.id == 'p2'
    assert evt.data.payload.raw == b'second'
    assert evt.data.payload.digest is None


def test_event_value_equality_and_slots():
    evt1 = event.new(name='OrderCreated', src='checkout')
    evt1.add_payload('p1', 'json', b'{"ok":true}', hash_alg='SHA256')
    restored = event.unmarshal(evt1.marshal())

    assert restored == evt1
    assert restored.data == evt1.data
    assert restored.data.header == evt1.data.header
    assert restored.data.payload == evt1.data.payload
    assert (evt1 == 'not-an-event') is False

    evt2 = event.unmarshal(evt1.marshal())
    evt2.set_name('Modified')
    assert evt2 != evt1
    assert not hasattr(evt1, '__dict__')


def test_event_unmarshal_enforces_max_bytes():
    evt = event.new(name='Big')
    raw_json = evt.marshal()
    with pytest.raises(ValueError, match='max_bytes'):
        event.unmarshal(raw_json, max_bytes=32)
    with pytest.raises(ValueError, match='max_bytes'):
        event.unmarshal(raw_json.encode('utf-8'), max_bytes=32)
    # Multi-byte UTF-8 under max_bytes char count (32 chars) but over byte budget (72 bytes).
    mb_str = json.dumps({'name': '你' * 20}, ensure_ascii=False)
    assert len(mb_str) == 32
    assert len(mb_str.encode('utf-8')) > 32
    with pytest.raises(ValueError, match='max_bytes'):
        event.unmarshal(mb_str, max_bytes=32)

    assert event.unmarshal(raw_json, max_bytes=None) == evt


if __name__ == '__main__':
    pytest.main()
