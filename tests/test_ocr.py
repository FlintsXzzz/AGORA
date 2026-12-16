import pytest
from fastapi.testclient import TestClient
import requests
from main import app

client = TestClient(app)


def test_extract_receipt_success(mocker):
    # Mock the requests.post to NVIDIA NIM
    mock_response = mocker.Mock()
    mock_response.status_code = 200
    mock_response.json.return_value = {
        "choices": [
            {
                "message": {
                    "content": '{"merchant_name": "Test Store", "category": "Food", "items": [{"item": "Coffee", "quantity": 1, "price": 20000}], "total_amount": 20000, "currency": "IDR"}'
                }
            }
        ]
    }
    mocker.patch("requests.post", return_value=mock_response)

    # Upload a dummy image
    response = client.post(
        "/extract-receipt",
        files={
            "file": ("test.jpg", b"\xff\xd8\xff\xe0" + b"\x00" * 1024, "image/jpeg")
        },
    )

    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "success"
    assert data["data"]["items"][0]["item"] == "Coffee"
    assert data["data"]["items"][0]["price"] == 20000.0


def test_extract_receipt_timeout(mocker):
    # Mock requests.post to raise a Timeout exception
    mocker.patch(
        "requests.post", side_effect=requests.exceptions.Timeout("Connection timed out")
    )

    response = client.post(
        "/extract-receipt",
        files={
            "file": ("test.jpg", b"\xff\xd8\xff\xe0" + b"\x00" * 1024, "image/jpeg")
        },
    )

    assert response.status_code == 502
    assert "timeout" in response.json()["detail"].lower()


def test_extract_receipt_nvidia_429(mocker):
    # Mock 429 Too Many Requests
    mock_response = mocker.Mock()
    mock_response.status_code = 429
    mock_response.text = "Too Many Requests"
    mocker.patch("requests.post", return_value=mock_response)

    response = client.post(
        "/extract-receipt",
        files={
            "file": ("test.jpg", b"\xff\xd8\xff\xe0" + b"\x00" * 1024, "image/jpeg")
        },
    )

    assert response.status_code == 503
    assert "sibuk" in response.json()["detail"].lower()


def test_extract_receipt_unreadable(mocker):
    # Mock the response to return no items, triggering the fallback failure
    mock_response = mocker.Mock()
    mock_response.status_code = 200
    mock_response.json.return_value = {
        "choices": [{"message": {"content": '{"items": [], "total_amount": 0}'}}]
    }
    mocker.patch("requests.post", return_value=mock_response)

    response = client.post(
        "/extract-receipt",
        files={
            "file": ("test.jpg", b"\xff\xd8\xff\xe0" + b"\x00" * 1024, "image/jpeg")
        },
    )

    assert response.status_code == 400
    assert "tidak terbaca jelas" in response.json()["detail"].lower()


def test_extract_receipt_rejects_oversized_file(mocker):
    mock_post = mocker.patch("requests.post")
    oversized = b"x" * (10 * 1024 * 1024 + 1)
    response = client.post(
        "/extract-receipt", files={"file": ("big.jpg", oversized, "image/jpeg")}
    )
    assert response.status_code == 413
    assert "melebihi batas" in response.json()["detail"].lower()
    mock_post.assert_not_called()


def test_extract_receipt_rejects_empty_file(mocker):
    mock_post = mocker.patch("requests.post")
    response = client.post(
        "/extract-receipt", files={"file": ("empty.jpg", b"", "image/jpeg")}
    )
    assert response.status_code == 400
    assert "kosong" in response.json()["detail"].lower()
    mock_post.assert_not_called()


@pytest.mark.parametrize("content_type", ["text/plain", "application/octet-stream"])
def test_extract_receipt_rejects_non_image_uploads(mocker, content_type):
    mock_post = mocker.patch("requests.post")
    response = client.post(
        "/extract-receipt", files={"file": ("test.bin", b"not an image", content_type)}
    )
    assert response.status_code == 415
    assert "tidak didukung" in response.json()["detail"].lower()
    mock_post.assert_not_called()


def test_extract_receipt_invalid_nvidia_shape_returns_502(mocker):
    mock_response = mocker.Mock()
    mock_response.status_code = 200
    mock_response.json.return_value = {"unexpected": "shape"}
    mocker.patch("requests.post", return_value=mock_response)

    response = client.post(
        "/extract-receipt",
        files={
            "file": ("test.jpg", b"\xff\xd8\xff\xe0" + b"\x00" * 1024, "image/jpeg")
        },
    )

    assert response.status_code == 502
    assert "tidak valid" in response.json()["detail"].lower()


def test_extract_receipt_non_json_nvidia_body_returns_502(mocker):
    mock_response = mocker.Mock()
    mock_response.status_code = 200
    mock_response.json.side_effect = ValueError("No JSON object could be decoded")
    mocker.patch("requests.post", return_value=mock_response)

    response = client.post(
        "/extract-receipt",
        files={
            "file": ("test.jpg", b"\xff\xd8\xff\xe0" + b"\x00" * 1024, "image/jpeg")
        },
    )

    assert response.status_code == 502
    assert "tidak valid" in response.json()["detail"].lower()


def test_extract_receipt_rejects_bytes_that_are_not_an_image(mocker):
    # Header claims image/jpeg but the bytes are plain text: the
    # magic-byte check must reject before any upstream call.
    mock_post = mocker.patch("requests.post")
    response = client.post(
        "/extract-receipt",
        files={"file": ("test.jpg", b"this is plain text, not a jpeg", "image/jpeg")},
    )
    assert response.status_code == 415
    assert "tidak didukung" in response.json()["detail"].lower()
    mock_post.assert_not_called()


def test_extract_receipt_accepts_png_magic_bytes(mocker):
    mock_response = mocker.Mock()
    mock_response.status_code = 200
    mock_response.json.return_value = {
        "choices": [
            {
                "message": {
                    "content": '{"merchant_name": "Toko", "items": [{"item": "Kopi", "quantity": 1, "price": 10000}], "total_amount": 10000}'
                }
            }
        ]
    }
    mocker.patch("requests.post", return_value=mock_response)

    png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 1024
    response = client.post(
        "/extract-receipt", files={"file": ("test.png", png_bytes, "image/png")}
    )
    assert response.status_code == 200


def test_extract_receipt_accepts_webp_magic_bytes(mocker):
    mock_response = mocker.Mock()
    mock_response.status_code = 200
    mock_response.json.return_value = {
        "choices": [
            {
                "message": {
                    "content": '{"items": [{"item": "Kopi", "quantity": 1, "price": 10000}], "total_amount": 10000}'
                }
            }
        ]
    }
    mocker.patch("requests.post", return_value=mock_response)

    webp_bytes = b"RIFF" + b"\x00\x00\x00\x00" + b"WEBP" + b"\x00" * 512
    response = client.post(
        "/extract-receipt", files={"file": ("test.webp", webp_bytes, "image/webp")}
    )
    assert response.status_code == 200


def test_extract_receipt_rejects_png_header_with_jpeg_bytes(mocker):
    # Declared image/png with a valid PNG signature but truncated/garbage
    # is still forwarded, while a declared image with NO known signature
    # must be rejected before the upstream call.
    mock_post = mocker.patch("requests.post")
    response = client.post(
        "/extract-receipt", files={"file": ("fake.png", b"\x00" * 64, "image/png")}
    )
    assert response.status_code == 415
    mock_post.assert_not_called()


# ---------------------------------------------------------------------------
# Rate limit, auth, and error-leak regression tests
# ---------------------------------------------------------------------------


def _valid_ocr_mock(mocker):
    mock_response = mocker.Mock()
    mock_response.status_code = 200
    mock_response.json.return_value = {
        "choices": [
            {
                "message": {
                    "content": '{"items": [{"item": "Kopi", "quantity": 1, "price": 10000}], "total_amount": 10000}'
                }
            }
        ]
    }
    return mocker.patch("requests.post", return_value=mock_response)


def test_extract_receipt_rate_limit_returns_429(mocker, monkeypatch):
    import main

    monkeypatch.setattr(main, "OCR_RATE_LIMIT_PER_MINUTE", 2)
    main.reset_ocr_rate_limiter()
    try:
        _valid_ocr_mock(mocker)
        files = {
            "file": ("test.jpg", b"\xff\xd8\xff\xe0" + b"\x00" * 1024, "image/jpeg")
        }

        assert client.post("/extract-receipt", files=files).status_code == 200
        assert client.post("/extract-receipt", files=files).status_code == 200

        third = client.post("/extract-receipt", files=files)
        assert third.status_code == 429
        assert "terlalu banyak" in third.json()["detail"].lower()
    finally:
        main.reset_ocr_rate_limiter()


def test_ocr_rate_limit_ignores_spoofed_xff_without_trust_proxy(mocker, monkeypatch):
    import main

    monkeypatch.setattr(main, "OCR_RATE_LIMIT_PER_MINUTE", 1)
    monkeypatch.setattr(main, "AI_ENGINE_TRUST_PROXY", False)
    main.reset_ocr_rate_limiter()
    try:
        _valid_ocr_mock(mocker)
        files = {
            "file": ("test.jpg", b"\xff\xd8\xff\xe0" + b"\x00" * 1024, "image/jpeg")
        }

        # All requests share the socket-peer bucket: a rotated spoofed
        # X-Forwarded-For must not buy a fresh quota.
        assert (
            client.post(
                "/extract-receipt", files=files, headers={"X-Forwarded-For": "1.1.1.1"}
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/extract-receipt", files=files, headers={"X-Forwarded-For": "2.2.2.2"}
            ).status_code
            == 429
        )
    finally:
        main.reset_ocr_rate_limiter()


def test_ocr_rate_limit_uses_xff_when_trust_proxy_enabled(mocker, monkeypatch):
    import main

    monkeypatch.setattr(main, "OCR_RATE_LIMIT_PER_MINUTE", 1)
    monkeypatch.setattr(main, "AI_ENGINE_TRUST_PROXY", True)
    main.reset_ocr_rate_limiter()
    try:
        _valid_ocr_mock(mocker)
        files = {
            "file": ("test.jpg", b"\xff\xd8\xff\xe0" + b"\x00" * 1024, "image/jpeg")
        }

        # The leftmost XFF entry is the client; distinct clients get
        # independent buckets and a repeat of the first is limited.
        assert (
            client.post(
                "/extract-receipt",
                files=files,
                headers={"X-Forwarded-For": "1.1.1.1, 10.0.0.1"},
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/extract-receipt", files=files, headers={"X-Forwarded-For": "2.2.2.2"}
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/extract-receipt", files=files, headers={"X-Forwarded-For": "1.1.1.1"}
            ).status_code
            == 429
        )
    finally:
        main.reset_ocr_rate_limiter()


def test_extract_receipt_requires_token_when_configured(mocker, monkeypatch):
    monkeypatch.setattr("main.AI_ENGINE_TOKEN", "test-engine-token")
    mock_post = mocker.patch("requests.post")

    response = client.post(
        "/extract-receipt",
        files={
            "file": ("test.jpg", b"\xff\xd8\xff\xe0" + b"\x00" * 1024, "image/jpeg")
        },
    )

    assert response.status_code == 401
    mock_post.assert_not_called()


def test_extract_receipt_generic_500_does_not_leak_exception(mocker):
    marker = "SECRET-UPSTREAM-MARKER"
    mocker.patch("requests.post", side_effect=RuntimeError(marker))

    response = client.post(
        "/extract-receipt",
        files={
            "file": ("test.jpg", b"\xff\xd8\xff\xe0" + b"\x00" * 1024, "image/jpeg")
        },
    )

    assert response.status_code == 500
    assert marker not in response.text


def test_validate_ocr_output_drops_unknown_fields():
    from main import validate_ocr_output

    result = validate_ocr_output(
        {
            "items": [{"item": "Kopi", "quantity": 1, "price": 10000}],
            "total_amount": 10000,
            "merchant_name": "Toko",
            "admin": True,
            "evil": {"nested": {"huge": "x" * 1000}},
        }
    )

    assert "admin" not in result
    assert "evil" not in result
    assert result["merchant_name"] == "Toko"
    assert result["items"] == [{"item": "Kopi", "quantity": 1, "price": 10000}]


# ---------------------------------------------------------------------------
# Derived MIME, OCR concurrency cap, bounded limiter state, log sanitizing
# ---------------------------------------------------------------------------


def test_extract_receipt_derives_mime_from_magic_bytes(mocker):
    mock_post = _valid_ocr_mock(mocker)

    # Declared image/jpeg, but the bytes are a GIF: the data-URL must use
    # the derived type, never the client-supplied header.
    gif_bytes = b"GIF89a" + b"\x00" * 64
    response = client.post(
        "/extract-receipt", files={"file": ("receipt.jpg", gif_bytes, "image/jpeg")}
    )

    assert response.status_code == 200
    sent_payload = mock_post.call_args.kwargs["json"]
    data_url = sent_payload["messages"][0]["content"][1]["image_url"]["url"]
    assert data_url.startswith("data:image/gif;base64,")


def test_extract_receipt_returns_503_when_ocr_slots_exhausted(mocker, monkeypatch):
    import threading

    import main

    semaphore = threading.BoundedSemaphore(1)
    assert semaphore.acquire(blocking=False)
    monkeypatch.setattr(main, "_ocr_semaphore", semaphore)
    mock_post = mocker.patch("requests.post")
    try:
        response = client.post(
            "/extract-receipt",
            files={
                "file": ("test.jpg", b"\xff\xd8\xff\xe0" + b"\x00" * 16, "image/jpeg")
            },
        )
    finally:
        semaphore.release()

    assert response.status_code == 503
    assert response.json()["detail"] == "OCR busy"
    mock_post.assert_not_called()


def test_ocr_slot_releases_after_use():
    import main

    with main._ocr_slot():
        pass
    # A leaked slot would raise 503 on the next acquire once exhausted;
    # re-entering proves release ran.
    with main._ocr_slot():
        pass


def test_rate_limit_state_bounded_under_spoofed_xff(mocker, monkeypatch):
    import main

    monkeypatch.setattr(main, "OCR_RATE_LIMIT_PER_MINUTE", 1)
    monkeypatch.setattr(main, "AI_ENGINE_TRUST_PROXY", True)
    monkeypatch.setattr(main, "_RATE_STATE_MAX_ENTRIES", 3)
    main.reset_ocr_rate_limiter()
    try:
        _valid_ocr_mock(mocker)
        files = {
            "file": ("test.jpg", b"\xff\xd8\xff\xe0" + b"\x00" * 16, "image/jpeg")
        }
        for index in range(8):
            response = client.post(
                "/extract-receipt",
                files=files,
                headers={"X-Forwarded-For": f"10.0.0.{index}"},
            )
            assert response.status_code == 200
        assert len(main._rate_state) <= 3
    finally:
        main.reset_ocr_rate_limiter()


def test_ocr_filename_log_sanitizes_newlines(mocker, caplog):
    import logging

    _valid_ocr_mock(mocker)
    caplog.set_level(logging.INFO, logger="rapikas.ai_engine")

    response = client.post(
        "/extract-receipt",
        files={
            "file": (
                "evil\r\nINJECTED: fake log line.jpg",
                b"\xff\xd8\xff\xe0" + b"\x00" * 16,
                "image/jpeg",
            )
        },
    )

    assert response.status_code == 200
    messages = [
        record.getMessage()
        for record in caplog.records
        if "Meneruskan task OCR" in record.getMessage()
    ]
    assert messages
    assert "\r" not in messages[0]
    assert "\n" not in messages[0]
    assert "INJECTED" in messages[0]


# ---------------------------------------------------------------------------
# Real (threaded) OCR concurrency, slot release on upstream failure,
# upstream error mapping.


def _ocr_upload():
    import io

    from fastapi import UploadFile
    from starlette.datastructures import Headers

    return UploadFile(
        file=io.BytesIO(b"\xff\xd8\xff\xe0" + b"\x00" * 16),
        filename="receipt.jpg",
        headers=Headers({"content-type": "image/jpeg"}),
    )


def _ocr_request():
    from starlette.requests import Request

    return Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/extract-receipt",
            "headers": [],
            "query_string": b"",
            "client": ("testclient", 1234),
        }
    )


def test_ocr_semaphore_enforces_real_concurrency(mocker, monkeypatch):
    """limit+1 concurrent calls: exactly limit reach upstream, the rest 503.

    Deterministic: upstream calls block on an Event, so the semaphore
    state is controlled by events, never by sleeps. The excess request
    must answer 503 *before* any slot is released, and a follow-up call
    proves no slot leaked.
    """
    import queue
    import threading

    import main

    limit = 2
    monkeypatch.setattr(main, "_ocr_semaphore", threading.BoundedSemaphore(limit))
    monkeypatch.setattr(main, "OCR_RATE_LIMIT_PER_MINUTE", 0)  # isolate the semaphore
    main.reset_ocr_rate_limiter()

    release = threading.Event()
    two_inside = threading.Event()
    inside = []
    inside_lock = threading.Lock()

    def fake_post(*args, **kwargs):
        with inside_lock:
            inside.append(threading.current_thread().name)
            if len(inside) == limit:
                two_inside.set()
        assert release.wait(timeout=10), "upstream call was never released"
        response = mocker.Mock()
        response.status_code = 200
        response.json.return_value = {
            "choices": [
                {
                    "message": {
                        "content": '{"items": [{"item": "Kopi", "quantity": 1, "price": 10000}], "total_amount": 10000}'
                    }
                }
            ]
        }
        return response

    mocker.patch("requests.post", side_effect=fake_post)

    results = queue.Queue()

    def call_endpoint():
        try:
            response = main.extract_receipt(
                request=_ocr_request(), file=_ocr_upload(), _token=None
            )
            results.put(("ok", response))
        except main.HTTPException as exc:
            results.put(("http", exc.status_code))

    threads = [
        threading.Thread(target=call_endpoint, name=f"ocr-{index}")
        for index in range(limit + 1)
    ]
    for thread in threads:
        thread.start()
    try:
        assert two_inside.wait(timeout=10), "limit calls never reached upstream"
        # While the limit slots are held, the only call that can finish
        # is the excess one: it must be rejected fast with 503.
        kind, value = results.get(timeout=5)
        assert (kind, value) == ("http", 503)
        assert len(inside) == limit
    finally:
        release.set()
    for thread in threads:
        thread.join(timeout=10)
    assert not any(thread.is_alive() for thread in threads)

    outcomes = [results.get(timeout=5) for _ in range(limit)]
    assert all(kind == "ok" for kind, _ in outcomes)
    assert len(inside) == limit

    # No slot leaked: a later call still acquires and succeeds.
    assert main.extract_receipt(
        request=_ocr_request(), file=_ocr_upload(), _token=None
    )["status"] == "success"


def test_ocr_slot_released_when_upstream_raises(mocker, monkeypatch):
    import threading

    import main

    monkeypatch.setattr(main, "_ocr_semaphore", threading.BoundedSemaphore(1))
    files = {"file": ("t.jpg", b"\xff\xd8\xff\xe0" + b"\x00" * 16, "image/jpeg")}

    mocker.patch("requests.post", side_effect=requests.exceptions.Timeout("boom"))
    assert client.post("/extract-receipt", files=files).status_code == 502

    # A leaked slot would answer 503 here; a released one reaches
    # upstream again.
    _valid_ocr_mock(mocker)
    assert client.post("/extract-receipt", files=files).status_code == 200


@pytest.mark.parametrize(
    "upstream_status,expected_status,expected_detail",
    [
        (401, 500, "Konfigurasi API Key OCR tidak valid"),
        (403, 500, "Konfigurasi API Key OCR tidak valid"),
        (500, 502, "mengalami gangguan"),
    ],
)
def test_extract_receipt_maps_upstream_errors(
    mocker, upstream_status, expected_status, expected_detail
):
    mock_response = mocker.Mock()
    mock_response.status_code = upstream_status
    mock_response.text = "upstream body"
    mocker.patch("requests.post", return_value=mock_response)

    response = client.post(
        "/extract-receipt",
        files={"file": ("t.jpg", b"\xff\xd8\xff\xe0" + b"\x00" * 16, "image/jpeg")},
    )

    assert response.status_code == expected_status
    assert expected_detail.lower() in response.json()["detail"].lower()
