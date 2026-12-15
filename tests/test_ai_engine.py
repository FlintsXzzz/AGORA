from main import (
    fallback_parse_items,
    normalize_items_from_receipt_data,
    normalize_numeric_token,
)


def test_normalize_numeric_token_simple():
    assert normalize_numeric_token("Rp 12.345") == 12345.0
    assert normalize_numeric_token("1.234,56") == 1234.56
    assert normalize_numeric_token("no-number") is None


def test_fallback_parse_items_basic():
    payload = {"raw_text": "Nasi Goreng 2 15000\nTeh Botol 1 5000\nTotal 35000"}
    items = fallback_parse_items(payload)
    assert isinstance(items, list)
    assert any("nasi goreng" in it["item"].lower() for it in items)


# Basic smoke test for empty payload
def test_fallback_parse_items_empty():
    assert fallback_parse_items({}) == []


def test_normalize_numeric_token_currency_and_grouping():
    assert normalize_numeric_token("Rp 1.234.567") == 1234567.0
    assert normalize_numeric_token("1,234") == 1234.0
    assert normalize_numeric_token("1.234,56") == 1234.56
    assert normalize_numeric_token("1000") == 1000.0


def test_fallback_parse_items_single_numeric_token():
    payload = {"raw_text": "Es Teh 12000"}
    items = fallback_parse_items(payload)
    assert len(items) == 1
    assert items[0]["item"].lower() == "es teh"
    assert items[0]["quantity"] == 1
    assert items[0]["price"] == 12000.0


def test_fallback_parse_items_grouped_price_qty_x_format():
    # Previously misparsed as quantity 1 @ 215000 via the token fallback.
    items = fallback_parse_items({"raw_text": "Kopi Susu 2x15.000"})
    assert items == [{"item": "Kopi Susu", "quantity": 2, "price": 15000.0}]


def test_fallback_parse_items_grouped_price_spaced_separator():
    # Previously polluted the item name with the separator ("... @"/"... x").
    items = fallback_parse_items({"raw_text": "Indomie Goreng 3 x 12.500"})
    assert items == [{"item": "Indomie Goreng", "quantity": 3, "price": 12500.0}]
    items = fallback_parse_items({"raw_text": "Teh Manis 2 @ 5.000"})
    assert items == [{"item": "Teh Manis", "quantity": 2, "price": 5000.0}]


def test_fallback_parse_items_grouped_price_first_format():
    # Previously quantity 1 @ 15.0002.
    items = fallback_parse_items({"raw_text": "Item 15.000x2"})
    assert items == [{"item": "Item", "quantity": 2, "price": 15000.0}]


def test_fallback_parse_items_grouped_prices_space_separated():
    payload = {"raw_text": "Nasi Goreng 2 15.000\nTeh Botol 1 5.000\nTotal 35.000"}
    items = fallback_parse_items(payload)
    assert items == [
        {"item": "Nasi Goreng", "quantity": 2, "price": 15000.0},
        {"item": "Teh Botol", "quantity": 1, "price": 5000.0},
    ]


def test_fallback_parse_items_multi_group_and_decimal_prices():
    items = fallback_parse_items({"raw_text": "Ayam Geprek 1.250.000"})
    assert items == [{"item": "Ayam Geprek", "quantity": 1, "price": 1250000.0}]
    items = fallback_parse_items({"raw_text": "Gula 1.234,56"})
    assert items == [{"item": "Gula", "quantity": 1, "price": 1234.56}]


def test_normalize_items_unit_price_from_line_total():
    # line_total_net is a line TOTAL: with quantity 2 it must be divided
    # out, not used as the unit price (which would double-count).
    items = normalize_items_from_receipt_data(
        {"items": [{"item": "Kopi", "quantity": 2, "line_total_net": "30.000"}]}
    )
    assert len(items) == 1
    assert items[0].quantity == 2
    assert items[0].price == 15000.0


def test_normalize_items_prefers_unit_price_effective():
    items = normalize_items_from_receipt_data(
        {
            "items": [
                {
                    "item": "Teh",
                    "quantity": 3,
                    "unit_price_effective": 4000,
                    "line_total_net": 12000,
                }
            ]
        }
    )
    assert items[0].price == 4000.0


def test_normalize_items_explicit_price_wins_over_line_total():
    items = normalize_items_from_receipt_data(
        {"items": [{"item": "Gula", "quantity": 2, "price": 5000, "line_total_net": 20000}]}
    )
    assert items[0].price == 5000.0


def test_normalize_items_line_total_single_quantity_unchanged():
    items = normalize_items_from_receipt_data(
        {"items": [{"item": "Roti", "quantity": 1, "line_total_net": 8000}]}
    )
    assert items[0].price == 8000.0


def test_docs_endpoints_disabled_when_token_configured():
    import os
    import subprocess
    import sys
    from pathlib import Path

    repo_root = Path(__file__).resolve().parents[1]
    env = dict(os.environ)
    env.update(
        {
            "DATABASE_URL": "sqlite:///:memory:",
            "NVIDIA_API_KEY": "dummy-key-for-testing",
            "AI_ENGINE_TOKEN": "secret-token",
        }
    )
    env.pop("AI_ENGINE_ALLOW_INSECURE", None)

    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import main; print(main.app.docs_url, main.app.redoc_url, main.app.openapi_url)",
        ],
        cwd=repo_root,
        env=env,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "None None None"


def test_docs_endpoints_available_in_dev_mode():
    from main import app

    assert app.docs_url == "/docs"
    assert app.redoc_url == "/redoc"
    assert app.openapi_url == "/openapi.json"


def test_normalize_items_skips_invalid_receipt_rows():
    from main import normalize_items_from_receipt_data

    items = normalize_items_from_receipt_data(
        {
            "items": [
                "not-a-dict",
                {"item": "Zero qty", "quantity": 0, "price": 1000},
                {"item": "Fractional qty", "quantity": 1.5, "price": 1000},
                {"item": "Negative price", "quantity": 1, "price": -5},
                {"item": "Good", "quantity": 2, "price": 1000},
            ]
        }
    )

    assert [item.item for item in items] == ["Good"]
    assert items[0].quantity == 2
    assert items[0].price == 1000.0


def test_normalize_items_handles_non_dict_receipt_data():
    from main import normalize_items_from_receipt_data

    assert normalize_items_from_receipt_data(None) == []
    assert normalize_items_from_receipt_data("not a dict") == []
    assert normalize_items_from_receipt_data({"items": None}) == []
