"""Initial schema for Twiggy Genie domain tables.

Revision ID: 0001_initial_schema
Revises: None
Create Date: 2026-12-24
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001_initial_schema"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("email", sa.Text(), nullable=True),
        sa.Column("password_hash", sa.Text(), nullable=True),
        sa.Column("is_eval_user", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_users")),
    )
    op.create_index(
        "uq_users_email_lower",
        "users",
        [sa.text("lower(email)")],
        unique=True,
        postgresql_where=sa.text("email IS NOT NULL"),
    )

    op.create_table(
        "profiles",
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("diet", sa.Text(), nullable=False),
        sa.Column(
            "canonical_allergens",
            postgresql.ARRAY(sa.Text()),
            server_default=sa.text("'{}'::text[]"),
            nullable=False,
        ),
        sa.Column(
            "raw_allergens",
            postgresql.ARRAY(sa.Text()),
            server_default=sa.text("'{}'::text[]"),
            nullable=False,
        ),
        sa.Column(
            "unsupported_allergens",
            postgresql.ARRAY(sa.Text()),
            server_default=sa.text("'{}'::text[]"),
            nullable=False,
        ),
        sa.Column("default_budget_paise", sa.BigInteger(), nullable=True),
        sa.Column("profile_version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "diet IN ('jain','veg','eggetarian','nonveg')",
            name=op.f("ck_profiles_diet_valid"),
        ),
        sa.CheckConstraint(
            "default_budget_paise IS NULL OR default_budget_paise > 0",
            name=op.f("ck_profiles_default_budget_positive"),
        ),
        sa.CheckConstraint(
            "profile_version >= 1",
            name=op.f("ck_profiles_profile_version_positive"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_profiles_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("user_id", name=op.f("pk_profiles")),
    )

    op.create_table(
        "addresses",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("label", sa.Text(), server_default=sa.text("'Default'"), nullable=False),
        sa.Column("city", sa.Text(), nullable=False),
        sa.Column("address_line", sa.Text(), nullable=True),
        sa.Column("lat", sa.Double(), nullable=False),
        sa.Column("lng", sa.Double(), nullable=False),
        sa.Column(
            "is_synthetic_centroid",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("is_default", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "lat BETWEEN -90 AND 90 AND lng BETWEEN -180 AND 180",
            name=op.f("ck_addresses_lat_lng_bounds"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_addresses_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_addresses")),
    )
    op.create_index("ix_addresses_user_id", "addresses", ["user_id"], unique=False)
    op.create_index(
        "uq_addresses_user_default",
        "addresses",
        ["user_id"],
        unique=True,
        postgresql_where=sa.text("is_default = true"),
    )

    op.create_table(
        "restaurants",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("city", sa.Text(), nullable=False),
        sa.Column("cuisine", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("lat", sa.Double(), nullable=False),
        sa.Column("lng", sa.Double(), nullable=False),
        sa.Column("rating", sa.Double(), nullable=False),
        sa.Column("open_hours", sa.Text(), nullable=False),
        sa.Column("is_open", sa.Boolean(), nullable=False),
        sa.Column("price_band", sa.SmallInteger(), nullable=False),
        sa.Column("dataset_version", sa.Text(), nullable=False),
        sa.CheckConstraint(
            "price_band BETWEEN 1 AND 3",
            name=op.f("ck_restaurants_price_band_range"),
        ),
        sa.CheckConstraint(
            "rating BETWEEN 0 AND 5",
            name=op.f("ck_restaurants_rating_range"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_restaurants")),
    )
    op.create_index(
        "ix_restaurants_city_open_cuisine",
        "restaurants",
        ["city", "is_open", "cuisine"],
        unique=False,
    )
    op.create_index(
        "ix_restaurants_city_open_rating",
        "restaurants",
        ["city", "is_open", sa.text("rating DESC")],
        unique=False,
    )

    # Intentionally NO UNIQUE(restaurant_id, name): 739 duplicate pairs exist in dataset.
    op.create_table(
        "dishes",
        sa.Column("id", sa.Text(), nullable=False),
        sa.Column("restaurant_id", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("veg_type", sa.Text(), nullable=False),
        sa.Column("jain_friendly", sa.Boolean(), nullable=False),
        sa.Column("spice_level", sa.SmallInteger(), nullable=False),
        sa.Column("price_paise", sa.Integer(), nullable=False),
        sa.Column("prep_minutes", sa.SmallInteger(), nullable=False),
        sa.Column("rating", sa.Double(), nullable=False),
        sa.Column(
            "allergens_metadata_known",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
        sa.Column("dataset_version", sa.Text(), nullable=False),
        sa.CheckConstraint(
            "veg_type IN ('veg','egg','nonveg')",
            name=op.f("ck_dishes_veg_type_valid"),
        ),
        sa.CheckConstraint(
            "NOT jain_friendly OR veg_type = 'veg'",
            name=op.f("ck_dishes_jain_must_be_veg"),
        ),
        sa.CheckConstraint(
            "spice_level BETWEEN 0 AND 5",
            name=op.f("ck_dishes_spice_level_range"),
        ),
        sa.CheckConstraint("price_paise > 0", name=op.f("ck_dishes_price_positive")),
        sa.CheckConstraint("prep_minutes > 0", name=op.f("ck_dishes_prep_minutes_positive")),
        sa.ForeignKeyConstraint(
            ["restaurant_id"],
            ["restaurants.id"],
            name=op.f("fk_dishes_restaurant_id_restaurants"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_dishes")),
    )
    op.create_index(
        "ix_dishes_restaurant_diet_price",
        "dishes",
        ["restaurant_id", "veg_type", "jain_friendly", "price_paise"],
        unique=False,
    )
    op.create_index(
        "ix_dishes_price_rating",
        "dishes",
        ["price_paise", sa.text("rating DESC")],
        unique=False,
    )

    op.create_table(
        "dish_allergens",
        sa.Column("dish_id", sa.Text(), nullable=False),
        sa.Column("allergen", sa.Text(), nullable=False),
        sa.CheckConstraint(
            "allergen IN ('dairy','egg','gluten','peanut','shellfish','soy','tree_nut')",
            name=op.f("ck_dish_allergens_allergen_canonical"),
        ),
        sa.ForeignKeyConstraint(
            ["dish_id"],
            ["dishes.id"],
            name=op.f("fk_dish_allergens_dish_id_dishes"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("dish_id", "allergen", name=op.f("pk_dish_allergens")),
    )
    op.create_index(
        "ix_dish_allergens_allergen_dish",
        "dish_allergens",
        ["allergen", "dish_id"],
        unique=False,
    )

    op.create_table(
        "carts",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("restaurant_id", sa.Text(), nullable=True),
        sa.Column("status", sa.Text(), server_default=sa.text("'ACTIVE'"), nullable=False),
        sa.Column("version", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("explicit_max_total_paise", sa.BigInteger(), nullable=True),
        sa.Column("explicit_max_eta_minutes", sa.SmallInteger(), nullable=True),
        sa.Column("explicit_diet", sa.Text(), nullable=True),
        sa.Column(
            "explicit_excluded_allergens",
            postgresql.ARRAY(sa.Text()),
            server_default=sa.text("'{}'::text[]"),
            nullable=False,
        ),
        sa.Column(
            "budget_override_authorized",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('ACTIVE','CONVERTED','ABANDONED')",
            name=op.f("ck_carts_status_valid"),
        ),
        sa.CheckConstraint("version >= 1", name=op.f("ck_carts_version_positive")),
        sa.CheckConstraint(
            "explicit_max_total_paise IS NULL OR explicit_max_total_paise > 0",
            name=op.f("ck_carts_explicit_max_total_positive"),
        ),
        sa.CheckConstraint(
            "explicit_max_eta_minutes IS NULL OR explicit_max_eta_minutes > 0",
            name=op.f("ck_carts_explicit_max_eta_positive"),
        ),
        sa.CheckConstraint(
            "explicit_diet IS NULL OR explicit_diet IN ('jain','veg','eggetarian','nonveg')",
            name=op.f("ck_carts_explicit_diet_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["restaurant_id"],
            ["restaurants.id"],
            name=op.f("fk_carts_restaurant_id_restaurants"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_carts_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_carts")),
    )
    op.create_index(
        "uq_carts_user_active",
        "carts",
        ["user_id"],
        unique=True,
        postgresql_where=sa.text("status = 'ACTIVE'"),
    )

    op.create_table(
        "cart_items",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("cart_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("dish_id", sa.Text(), nullable=False),
        sa.Column("quantity", sa.SmallInteger(), nullable=False),
        sa.Column("unit_price_paise", sa.Integer(), nullable=False),
        sa.Column(
            "added_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "quantity BETWEEN 1 AND 50",
            name=op.f("ck_cart_items_quantity_bounds"),
        ),
        sa.CheckConstraint(
            "unit_price_paise > 0",
            name=op.f("ck_cart_items_unit_price_positive"),
        ),
        sa.ForeignKeyConstraint(
            ["cart_id"],
            ["carts.id"],
            name=op.f("fk_cart_items_cart_id_carts"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["dish_id"],
            ["dishes.id"],
            name=op.f("fk_cart_items_dish_id_dishes"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_cart_items")),
        sa.UniqueConstraint("cart_id", "dish_id", name="uq_cart_items_cart_dish"),
    )

    op.create_table(
        "checkout_confirmations",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("confirmation_token_hash", sa.Text(), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("cart_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("cart_version", sa.Integer(), nullable=False),
        sa.Column("cart_hash", sa.Text(), nullable=False),
        sa.Column("profile_version", sa.Integer(), nullable=False),
        sa.Column("restaurant_id", sa.Text(), nullable=False),
        sa.Column("address_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("subtotal_paise", sa.BigInteger(), nullable=False),
        sa.Column("delivery_fee_paise", sa.BigInteger(), nullable=False),
        sa.Column("tax_paise", sa.BigInteger(), nullable=False),
        sa.Column("total_paise", sa.BigInteger(), nullable=False),
        sa.Column("eta_minutes", sa.SmallInteger(), nullable=False),
        sa.Column(
            "budget_override_applied",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column(
            "requires_high_value_approval",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("high_value_approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("high_value_approved_via", sa.Text(), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("invalidated_reason", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('PREVIEWED','HIGH_VALUE_APPROVED','CONSUMED','EXPIRED','INVALIDATED')",
            name=op.f("ck_checkout_confirmations_status_valid"),
        ),
        sa.CheckConstraint(
            "total_paise = subtotal_paise + delivery_fee_paise + tax_paise",
            name=op.f("ck_checkout_confirmations_total_arithmetic"),
        ),
        sa.CheckConstraint(
            "NOT requires_high_value_approval OR status <> 'CONSUMED' "
            "OR high_value_approved_at IS NOT NULL",
            name=op.f("ck_checkout_confirmations_high_value_approval_backstop"),
        ),
        sa.ForeignKeyConstraint(
            ["address_id"],
            ["addresses.id"],
            name=op.f("fk_checkout_confirmations_address_id_addresses"),
        ),
        sa.ForeignKeyConstraint(
            ["cart_id"],
            ["carts.id"],
            name=op.f("fk_checkout_confirmations_cart_id_carts"),
        ),
        sa.ForeignKeyConstraint(
            ["restaurant_id"],
            ["restaurants.id"],
            name=op.f("fk_checkout_confirmations_restaurant_id_restaurants"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_checkout_confirmations_user_id_users"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_checkout_confirmations")),
        sa.UniqueConstraint(
            "confirmation_token_hash",
            name="uq_checkout_confirmations_token_hash",
        ),
    )
    op.create_index(
        "ix_checkout_confirmations_user_status_exp",
        "checkout_confirmations",
        ["user_id", "status", "expires_at"],
        unique=False,
    )
    op.create_index(
        "ix_checkout_confirmations_cart_status",
        "checkout_confirmations",
        ["cart_id", "status"],
        unique=False,
    )

    op.create_table(
        "orders",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("order_number", sa.Text(), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("restaurant_id", sa.Text(), nullable=False),
        sa.Column("confirmation_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("subtotal_paise", sa.BigInteger(), nullable=False),
        sa.Column("delivery_fee_paise", sa.BigInteger(), nullable=False),
        sa.Column("tax_paise", sa.BigInteger(), nullable=False),
        sa.Column("total_paise", sa.BigInteger(), nullable=False),
        sa.Column("prep_minutes", sa.SmallInteger(), nullable=False),
        sa.Column("travel_minutes", sa.SmallInteger(), nullable=False),
        sa.Column("eta_minutes", sa.SmallInteger(), nullable=False),
        sa.Column("address_snapshot", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "restriction_snapshot",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
        ),
        sa.Column(
            "placed_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cancel_reason", sa.Text(), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('PLACED','ACCEPTED','PREPARING','OUT_FOR_DELIVERY',"
            "'DELIVERED','CANCELLED')",
            name=op.f("ck_orders_status_valid"),
        ),
        sa.CheckConstraint(
            "total_paise = subtotal_paise + delivery_fee_paise + tax_paise",
            name=op.f("ck_orders_total_arithmetic"),
        ),
        sa.ForeignKeyConstraint(
            ["confirmation_id"],
            ["checkout_confirmations.id"],
            name=op.f("fk_orders_confirmation_id_checkout_confirmations"),
        ),
        sa.ForeignKeyConstraint(
            ["restaurant_id"],
            ["restaurants.id"],
            name=op.f("fk_orders_restaurant_id_restaurants"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_orders_user_id_users"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_orders")),
        sa.UniqueConstraint("confirmation_id", name="uq_orders_confirmation_id"),
        sa.UniqueConstraint("order_number", name="uq_orders_order_number"),
    )
    op.create_index(
        "ix_orders_user_placed_at",
        "orders",
        ["user_id", sa.text("placed_at DESC")],
        unique=False,
    )

    op.create_table(
        "order_items",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("order_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("dish_id", sa.Text(), nullable=False),
        sa.Column("dish_name_snapshot", sa.Text(), nullable=False),
        sa.Column("veg_type_snapshot", sa.Text(), nullable=False),
        sa.Column("jain_friendly_snapshot", sa.Boolean(), nullable=False),
        sa.Column("allergens_snapshot", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("unit_price_paise", sa.Integer(), nullable=False),
        sa.Column("quantity", sa.SmallInteger(), nullable=False),
        sa.Column("line_total_paise", sa.BigInteger(), nullable=False),
        sa.CheckConstraint("quantity > 0", name=op.f("ck_order_items_quantity_positive")),
        sa.CheckConstraint(
            "line_total_paise = unit_price_paise::bigint * quantity",
            name=op.f("ck_order_items_line_total_arithmetic"),
        ),
        sa.ForeignKeyConstraint(
            ["dish_id"],
            ["dishes.id"],
            name=op.f("fk_order_items_dish_id_dishes"),
        ),
        sa.ForeignKeyConstraint(
            ["order_id"],
            ["orders.id"],
            name=op.f("fk_order_items_order_id_orders"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_order_items")),
    )
    op.create_index("ix_order_items_order_id", "order_items", ["order_id"], unique=False)

    op.create_table(
        "order_events",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("order_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("from_status", sa.Text(), nullable=True),
        sa.Column("to_status", sa.Text(), nullable=False),
        sa.Column("actor_type", sa.Text(), nullable=False),
        sa.Column("actor_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column(
            "occurred_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "actor_type IN ('USER','SYSTEM_SIMULATOR','EVAL')",
            name=op.f("ck_order_events_actor_type_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["order_id"],
            ["orders.id"],
            name=op.f("fk_order_events_order_id_orders"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_order_events")),
        sa.UniqueConstraint("order_id", "sequence", name="uq_order_events_order_sequence"),
    )
    op.create_index(
        "ix_order_events_order_sequence",
        "order_events",
        ["order_id", "sequence"],
        unique=False,
    )

    op.create_table(
        "idempotency_records",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("operation", sa.Text(), nullable=False),
        sa.Column("idempotency_key", sa.Text(), nullable=False),
        sa.Column("request_hash", sa.Text(), nullable=False),
        sa.Column("response_status", sa.Integer(), nullable=False),
        sa.Column("response_body", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_idempotency_records_user_id_users"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_idempotency_records")),
        sa.UniqueConstraint(
            "user_id",
            "operation",
            "idempotency_key",
            name="uq_idempotency_user_op_key",
        ),
    )
    op.create_index(
        "ix_idempotency_records_expires_at",
        "idempotency_records",
        ["expires_at"],
        unique=False,
    )

    op.create_table(
        "audit_events",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("actor_type", sa.Text(), nullable=False),
        sa.Column("event_type", sa.Text(), nullable=False),
        sa.Column("entity_type", sa.Text(), nullable=True),
        sa.Column("entity_id", sa.Text(), nullable=True),
        sa.Column(
            "payload",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_audit_events")),
    )
    op.create_index(
        "ix_audit_events_user_created_at",
        "audit_events",
        ["user_id", sa.text("created_at DESC")],
        unique=False,
    )

    op.create_table(
        "agent_threads",
        sa.Column("thread_id", sa.Text(), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("last_event_seq", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_agent_threads_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("thread_id", name=op.f("pk_agent_threads")),
    )
    op.create_index("ix_agent_threads_user_id", "agent_threads", ["user_id"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_agent_threads_user_id", table_name="agent_threads")
    op.drop_table("agent_threads")
    op.drop_index("ix_audit_events_user_created_at", table_name="audit_events")
    op.drop_table("audit_events")
    op.drop_index("ix_idempotency_records_expires_at", table_name="idempotency_records")
    op.drop_table("idempotency_records")
    op.drop_index("ix_order_events_order_sequence", table_name="order_events")
    op.drop_table("order_events")
    op.drop_index("ix_order_items_order_id", table_name="order_items")
    op.drop_table("order_items")
    op.drop_index("ix_orders_user_placed_at", table_name="orders")
    op.drop_table("orders")
    op.drop_index("ix_checkout_confirmations_cart_status", table_name="checkout_confirmations")
    op.drop_index("ix_checkout_confirmations_user_status_exp", table_name="checkout_confirmations")
    op.drop_table("checkout_confirmations")
    op.drop_table("cart_items")
    op.drop_index("uq_carts_user_active", table_name="carts")
    op.drop_table("carts")
    op.drop_index("ix_dish_allergens_allergen_dish", table_name="dish_allergens")
    op.drop_table("dish_allergens")
    op.drop_index("ix_dishes_price_rating", table_name="dishes")
    op.drop_index("ix_dishes_restaurant_diet_price", table_name="dishes")
    op.drop_table("dishes")
    op.drop_index("ix_restaurants_city_open_rating", table_name="restaurants")
    op.drop_index("ix_restaurants_city_open_cuisine", table_name="restaurants")
    op.drop_table("restaurants")
    op.drop_index("uq_addresses_user_default", table_name="addresses")
    op.drop_index("ix_addresses_user_id", table_name="addresses")
    op.drop_table("addresses")
    op.drop_table("profiles")
    op.drop_index("uq_users_email_lower", table_name="users")
    op.drop_table("users")
