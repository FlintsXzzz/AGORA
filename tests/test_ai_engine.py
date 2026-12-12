from main import normalize_numeric_token, fallback_parse_items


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
