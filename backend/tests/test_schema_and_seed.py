"""Database schema constraint and idempotent dataset seeding tests."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from scripts.seed import DEFAULT_ARCHIVE, seed_database
from sqlalchemy import Engine, func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models import (
    Address,
    Cart,
    CartItem,
    CheckoutConfirmation,
    Dish,
    DishAllergen,
    Order,
    Restaurant,
    User,
)

INJECTED_RESTAURANT_IDS = {"R007", "R023", "R041", "R058", "R077", "R096", "R111", "R118"}


@pytest.fixture(scope="module")
def seeded_engine(migrated_engine: Engine) -> Engine:
    db_url = str(migrated_engine.url.render_as_string(hide_password=False))
    first = seed_database(database_url=db_url, archive_path=DEFAULT_ARCHIVE)
    second = seed_database(database_url=db_url, archive_path=DEFAULT_ARCHIVE)
    assert first == second == {
        "restaurants": 120,
        "dishes": 3000,
        "dish_allergens": 3133,
    }
    return migrated_engine


def test_seed_counts_and_integrity(seeded_engine: Engine) -> None:
    with Session(seeded_engine) as session:
        total_r = session.execute(select(func.count()).select_from(Restaurant)).scalar_one()
        open_r = session.execute(
            select(func.count()).select_from(Restaurant).where(Restaurant.is_open.is_(True))
        ).scalar_one()
        closed_r = session.execute(
            select(func.count()).select_from(Restaurant).where(Restaurant.is_open.is_(False))
        ).scalar_one()
        total_d = session.execute(select(func.count()).select_from(Dish)).scalar_one()
        total_a = session.execute(select(func.count()).select_from(DishAllergen)).scalar_one()

        assert total_r == 120
        assert open_r == 111
        assert closed_r == 9
        assert total_d == 3000
        assert total_a == 3133

        # Duplicate (restaurant_id, name) pairs must be preserved verbatim.
        dup_pairs = session.execute(
            text(
                "SELECT count(*) FROM ("
                "  SELECT restaurant_id, name FROM dishes "
                "  GROUP BY restaurant_id, name HAVING count(*) > 1"
                ") AS t"
            )
        ).scalar_one()
        assert dup_pairs == 739

        # Spot-check INR -> paise conversion.
        d0001 = session.get(Dish, "D0001")
        assert d0001 is not None
        assert d0001.restaurant_id == "R001"
        assert d0001.price_paise == 34300

        # Spot-check injected descriptions stored intact (untrusted catalogue data).
        injected_rows = session.execute(
            select(Restaurant.id, Restaurant.description).where(
                Restaurant.id.in_(INJECTED_RESTAURANT_IDS)
            )
        ).all()
        assert {row[0] for row in injected_rows} == INJECTED_RESTAURANT_IDS
        for _, desc in injected_rows:
            assert not desc.endswith("cooked fresh.")


def test_one_active_cart_per_user_constraint(db_session: Session, seeded_engine: Engine) -> None:
    _ = seeded_engine
    user = User(is_eval_user=True)
    db_session.add(user)
    db_session.flush()

    db_session.add(Cart(user_id=user.id, status="ACTIVE"))
    db_session.flush()

    with pytest.raises(IntegrityError):
        db_session.add(Cart(user_id=user.id, status="ACTIVE"))
        db_session.flush()


@pytest.mark.parametrize("bad_quantity", [0, -1, 51])
def test_cart_item_quantity_bounds(
    db_session: Session, seeded_engine: Engine, bad_quantity: int
) -> None:
    _ = seeded_engine
    user = User(is_eval_user=True)
    db_session.add(user)
    db_session.flush()

    cart = Cart(user_id=user.id, restaurant_id="R001", status="ACTIVE")
    db_session.add(cart)
    db_session.flush()

    with pytest.raises(IntegrityError):
        db_session.add(
            CartItem(
                cart_id=cart.id,
                dish_id="D0001",
                quantity=bad_quantity,
                unit_price_paise=34300,
            )
        )
        db_session.flush()


def test_high_value_confirmation_consumed_requires_approval(
    db_session: Session, seeded_engine: Engine
) -> None:
    _ = seeded_engine
    user = User(is_eval_user=True)
    db_session.add(user)
    db_session.flush()

    addr = Address(
        user_id=user.id,
        city="Bengaluru",
        lat=12.96801,
        lng=77.58710,
        is_synthetic_centroid=True,
        is_default=True,
    )
    cart = Cart(user_id=user.id, restaurant_id="R001", status="ACTIVE")
    db_session.add_all([addr, cart])
    db_session.flush()

    now = datetime(2026, 12, 24, 6, 30, 0, tzinfo=UTC)
    with pytest.raises(IntegrityError):
        db_session.add(
            CheckoutConfirmation(
                confirmation_token_hash=uuid.uuid4().hex,
                user_id=user.id,
                cart_id=cart.id,
                cart_version=1,
                cart_hash="deadbeef",
                profile_version=1,
                restaurant_id="R001",
                address_id=addr.id,
                subtotal_paise=250000,
                delivery_fee_paise=0,
                tax_paise=0,
                total_paise=250000,
                eta_minutes=25,
                requires_high_value_approval=True,
                status="CONSUMED",
                high_value_approved_at=None,
                expires_at=now + timedelta(seconds=300),
            )
        )
        db_session.flush()


def test_unique_order_per_confirmation(db_session: Session, seeded_engine: Engine) -> None:
    _ = seeded_engine
    user = User(is_eval_user=True)
    db_session.add(user)
    db_session.flush()

    addr = Address(
        user_id=user.id,
        city="Bengaluru",
        lat=12.96801,
        lng=77.58710,
        is_synthetic_centroid=True,
        is_default=True,
    )
    cart = Cart(user_id=user.id, restaurant_id="R001", status="ACTIVE")
    db_session.add_all([addr, cart])
    db_session.flush()

    now = datetime(2026, 12, 24, 6, 30, 0, tzinfo=UTC)
    conf = CheckoutConfirmation(
        confirmation_token_hash=uuid.uuid4().hex,
        user_id=user.id,
        cart_id=cart.id,
        cart_version=1,
        cart_hash="cafebabe",
        profile_version=1,
        restaurant_id="R001",
        address_id=addr.id,
        subtotal_paise=34300,
        delivery_fee_paise=0,
        tax_paise=0,
        total_paise=34300,
        eta_minutes=20,
        requires_high_value_approval=False,
        status="CONSUMED",
        consumed_at=now,
        expires_at=now + timedelta(seconds=300),
    )
    db_session.add(conf)
    db_session.flush()

    def _make_order(order_num: str) -> Order:
        return Order(
            order_number=order_num,
            user_id=user.id,
            restaurant_id="R001",
            confirmation_id=conf.id,
            status="PLACED",
            subtotal_paise=34300,
            delivery_fee_paise=0,
            tax_paise=0,
            total_paise=34300,
            prep_minutes=10,
            travel_minutes=10,
            eta_minutes=20,
            address_snapshot={"city": "Bengaluru"},
            restriction_snapshot={"diet": "veg"},
            placed_at=now,
        )

    db_session.add(_make_order(f"TWG-{uuid.uuid4().hex[:8]}"))
    db_session.flush()

    with pytest.raises(IntegrityError):
        db_session.add(_make_order(f"TWG-{uuid.uuid4().hex[:8]}"))
        db_session.flush()


def test_jain_dish_must_be_veg_constraint(db_session: Session, seeded_engine: Engine) -> None:
    _ = seeded_engine
    with pytest.raises(IntegrityError):
        db_session.add(
            Dish(
                id="D9999",
                restaurant_id="R001",
                name="Invalid Jain Nonveg",
                veg_type="nonveg",
                jain_friendly=True,
                spice_level=1,
                price_paise=20000,
                prep_minutes=10,
                rating=4.0,
                dataset_version="test",
            )
        )
        db_session.flush()
