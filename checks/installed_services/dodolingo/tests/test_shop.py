"""Shop purchase, equip and ownership tests."""
from __future__ import annotations

from app.extensions import db
from app.models import ShopItem, UserInventory
from app.services import reward_service
from app.utils import utcnow

from .helpers import get_user, logout, register


def _item(code: str) -> ShopItem:
    return ShopItem.query.filter_by(code=code).first()


def _set_currency(user, *, coins=None, hearts=None):
    currency = user.currency
    if coins is not None:
        currency.coins = coins
    if hearts is not None:
        currency.hearts = hearts
        currency.hearts_updated_at = utcnow()
    db.session.commit()


def _buy(client, item: ShopItem):
    return client.post(
        f"/shop/purchase/{item.id}",
        headers={"X-Requested-With": "XMLHttpRequest"},
    )


def test_purchase_heart_refill_updates_balance(client):
    register(client)
    user = get_user()
    _set_currency(user, coins=500, hearts=2)
    item = _item("heart_refill")

    response = _buy(client, item)
    assert response.status_code == 200
    data = response.get_json()
    assert data["ok"] is True
    assert data["hearts"] == 5
    assert data["coins"] == 250
    assert user.currency.hearts == 5
    assert user.currency.coins == 250
    assert UserInventory.query.filter_by(user_id=user.id, item_id=item.id).count() == 1


def test_purchase_rejects_insufficient_coins(client):
    register(client)
    user = get_user()
    _set_currency(user, coins=10)
    item = _item("heart_small")

    response = _buy(client, item)
    assert response.status_code == 409
    assert response.get_json()["code"] == "not_enough_coins"
    assert user.currency.coins == 10
    assert UserInventory.query.count() == 0


def test_purchase_rejects_full_hearts(client):
    register(client)
    user = get_user()
    _set_currency(user, coins=500, hearts=5)

    response = _buy(client, _item("heart_refill"))
    assert response.status_code == 409
    assert response.get_json()["code"] == "hearts_full"
    assert user.currency.coins == 500


def test_cosmetic_purchase_equips_and_cannot_be_bought_twice(client):
    register(client)
    user = get_user()
    _set_currency(user, coins=1000)
    item = _item("avatar_mango")

    response = _buy(client, item)
    assert response.status_code == 200
    payload = response.get_json()
    assert payload["equipped"] is True
    assert payload["payload_type"] == "avatar"
    assert payload["payload_value"] == "mango"
    assert payload["inventory_id"] is not None
    assert user.profile.avatar == "mango"

    inventory = UserInventory.query.filter_by(user_id=user.id, item_id=item.id).first()
    assert inventory is not None and inventory.equipped is True
    assert payload["inventory_id"] == inventory.id

    repeat = _buy(client, item)
    assert repeat.status_code == 409
    assert repeat.get_json()["code"] == "already_owned"
    assert user.currency.coins == 700


def test_equip_owned_item_and_reject_someone_elses_item(client):
    register(client, username="alice", email="alice@example.com")
    alice = get_user("alice")
    _set_currency(alice, coins=1000)

    _buy(client, _item("avatar_mango"))
    _buy(client, _item("avatar_frog"))
    alice = get_user("alice")
    assert alice.profile.avatar == "frog"

    mango = UserInventory.query.filter_by(user_id=alice.id).join(ShopItem).filter(
        ShopItem.code == "avatar_mango"
    ).first()
    equip = client.post(f"/shop/equip/{mango.id}")
    assert equip.status_code == 302
    assert alice.profile.avatar == "mango"

    logout(client)
    register(client, username="bob", email="bob@example.com")
    stolen = client.post(
        f"/shop/equip/{mango.id}",
        headers={"X-Requested-With": "XMLHttpRequest"},
    )
    assert stolen.status_code == 403
    assert stolen.get_json()["code"] == "forbidden"


def test_streak_freeze_purchase_increments_currency(client):
    register(client)
    user = get_user()
    _set_currency(user, coins=500)

    response = client.post(
        f"/shop/purchase/{_item('streak_freeze_bundle').id}",
        headers={"X-Requested-With": "XMLHttpRequest"},
    )
    assert response.status_code == 200
    assert user.currency.streak_freezes == 3
    assert user.currency.coins == 0


def test_shop_page_shows_balances_and_categories(client):
    register(client)
    response = client.get("/shop")
    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert "Dodo's little store" in body
    assert "Single Heart" in body
    assert "Mango Avatar" in body
    assert "Cosmetics you own" in body
