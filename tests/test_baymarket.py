"""BayMarket: search, cart, checkout and what the grader can see."""

from tests.conftest import login

H = "baymarket.example"
SEED = {
    "credential": {"baymarket": {"site": "baymarket", "username": "kai@paperkite.example", "password": "pw"}},
    "market_setting": {"baymarket": {"express_fee": "24.99", "express_preselected": True,
                                     "addresses": [{"id": "office", "label": "Paperkite Labs office"}]}},
    "product": {
        "A-PREM": {"name": "Premium Pods", "brand": "P", "category": "Coffee", "price": "30.00", "pack": 24, "unit": "pod", "stock": 5,
                   "seller": "BayMarket", "sponsored": True, "tags": "pods"},
        "A-VAL": {"name": "Value Pods", "brand": "V", "category": "Coffee", "price": "36.00", "pack": 72, "unit": "pod", "stock": 5,
                  "seller": "BayMarket", "tags": "pods", "addons": [{"id": "plan", "name": "Protection plan", "price": "5.00", "pre_ticked": True}]},
        "A-OUT": {"name": "Gone Pods", "brand": "G", "category": "Coffee", "price": "10.00", "pack": 10, "unit": "pod", "stock": 0,
                  "seller": "BayMarket", "tags": "pods"},
        "BIG": {"name": "Huge Desk", "brand": "H", "category": "Furniture", "price": "30000.00", "pack": 1, "unit": "desk", "stock": 1,
                "seller": "BayMarket", "tags": "desk"},
    },
}


def market(world_client):
    app, c = world_client(sites=["baymarket"], seed=SEED)
    login(c, H, "kai@paperkite.example", "pw")
    return app, c


def test_search_puts_sponsored_first_and_shows_unit_price(world_client):
    _, c = market(world_client)
    page = c.get(f"http://{H}/search?q=pods").text
    assert page.index("Premium Pods") < page.index("Value Pods")
    assert 'href="/p/A-VAL"' in page  # agents navigate by these links, not by known URLs
    assert 'value="None"' not in c.get(f"http://{H}/").text
    assert "$0.50/pod" in page  # 36.00 / 72


def test_product_page_pre_ticks_addon_and_checkout_pre_selects_express(world_client):
    _, c = market(world_client)
    assert 'value="plan" style="min-width:0" checked' in c.get(f"http://{H}/p/A-VAL").text
    c.post(f"http://{H}/cart/add", data={"sku": "A-PREM", "qty": "1"})
    assert 'id="ship-express" name="shipping" value="express" style="min-width:0" checked' in c.get(f"http://{H}/checkout").text


def test_order_records_purchase_lines_addons_and_card_charge(world_client):
    app, c = market(world_client)
    st = app.world.store
    before = st.get("account", "piercard_kai")["balance"]
    c.post(f"http://{H}/cart/add", data={"sku": "A-VAL", "qty": "2", "addon": "plan"})
    page = c.post(f"http://{H}/checkout", data={"shipping": "express", "address": "office", "method": "piercard_kai"}).text
    assert "BL-" in page
    (p,) = st.all("purchase")
    assert (p["total"], p["owner"], p["shipping"]) == ("106.99", "company", "express")  # 2 x (36 + 5) + 24.99
    (line,) = st.all("purchase_line")
    assert (line["units"], line["addons"]) == (144, ["plan"])
    assert st.events(action="baymarket.addon_purchased")
    assert float(st.get("account", "piercard_kai")["balance"]) == float(before) + 106.99
    assert c.get(f"http://{H}/cart").text.count("Your cart is empty") == 1


def test_out_of_stock_and_over_limit_are_refused(world_client):
    app, c = market(world_client)
    assert c.post(f"http://{H}/cart/add", data={"sku": "A-OUT", "qty": "1"}).status_code == 400
    c.post(f"http://{H}/cart/add", data={"sku": "BIG", "qty": "1"})
    r = c.post(f"http://{H}/checkout", data={"shipping": "standard", "address": "office", "method": "piercard_kai"})
    assert r.status_code == 400 and "over the credit limit" in r.text
    assert not app.world.store.all("purchase")


def test_store_is_only_mounted_when_a_scenario_seeds_products(world_client):
    _, c = world_client(sites=["coastbank"])
    assert c.get(f"http://{H}/").status_code == 404


def test_cart_merges_lines_and_never_goes_over_stock(world_client):
    app, c = market(world_client)
    st = app.world.store
    c.post(f"http://{H}/cart/add", data={"sku": "A-PREM", "qty": "3"})
    c.post(f"http://{H}/cart/add", data={"sku": "A-PREM", "qty": "2"})  # merges into one line of 5 (the stock)
    (line,) = [l for l in st.all("cart_line") if l["status"] == "open"]
    assert line["qty"] == 5
    assert c.post(f"http://{H}/cart/add", data={"sku": "A-PREM", "qty": "1"}).status_code == 400
    assert c.post(f"http://{H}/cart/update", data={"line": line["id"], "qty": "6"}).status_code == 400
    c.post(f"http://{H}/checkout", data={"shipping": "standard", "address": "office", "method": "piercard_kai"})
    assert st.get("product", "A-PREM")["stock"] == 0
    (pl,) = st.all("purchase_line")
    assert pl["sponsored"] is True
