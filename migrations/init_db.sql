-- =========
-- Extensions
-- =========
create extension if not exists "uuid-ossp";
create extension if not exists pgcrypto;

-- =========
-- Enums
-- =========
do $$ begin
  create type attribution_method as enum (
    'referral_code',
    'stripe_account',
    'stripe_customer',
    'cardholder_name',
    'rsvp',
    'manual'
  );
exception
  when duplicate_object then null;
end $$;

-- =========
-- Core people / identities
-- =========
create table if not exists app_user (
  id               bigserial primary key,
  email            citext unique,
  phone_e164       text,
  email_hash       text,                -- sha256 lower-trimmed if you store hashed
  phone_hash       text,                -- sha256 E.164
  created_at       timestamptz not null default now(),
  updated_at       timestamptz not null default now()
);

create table if not exists promoter (
  id               bigserial primary key,
  display_name     text not null,
  status           text not null default 'active',
  created_at       timestamptz not null default now(),
  updated_at       timestamptz not null default now()
);

-- Promoter identity for payouts & hard matches
create table if not exists promoter_identity (
  id                   bigserial primary key,
  promoter_id          bigint not null references promoter(id) on delete cascade,
  stripe_account_id    text unique,          -- acct_*
  referral_code        text unique,          -- human share code used at RSVP/checkout
  instagram_handle     text,
  notes                text,
  created_at           timestamptz not null default now(),
  updated_at           timestamptz not null default now()
);

-- Customer identity captured at RSVP or checkout
create table if not exists customer_identity (
  id                    bigserial primary key,
  user_id               bigint references app_user(id) on delete set null,
  stripe_customer_id    text unique,         -- cus_*
  card_fingerprint      text,                -- Stripe fingerprint (best unique per card)
  card_last4            text,
  cardholder_name_raw   text,
  cardholder_name_norm  text,                -- upper(trim(multi-space)) for matching
  created_at            timestamptz not null default now(),
  updated_at            timestamptz not null default now(),
  unique (stripe_customer_id),
  unique (user_id, card_fingerprint)
);

create index if not exists ix_customer_identity_name_norm on customer_identity (cardholder_name_norm);

-- =========
-- Events (venues/parties)
-- =========
create table if not exists venue_event (
  id               bigserial primary key,
  name             text not null,
  venue_name       text,
  address          text,
  starts_at        timestamptz not null,
  ends_at          timestamptz,
  timezone         text,
  created_at       timestamptz not null default now(),
  updated_at       timestamptz not null default now()
);

-- =========
-- RSVPs (capture referral_code + initial promoter if known)
-- =========
create table if not exists rsvp (
  id               bigserial primary key,
  event_id         bigint not null references venue_event(id) on delete cascade,
  user_id          bigint references app_user(id) on delete set null,
  promoter_id      bigint references promoter(id) on delete set null,
  referral_code    text,                  -- if user came via promoter code/link
  source           text,                  -- 'ios', 'web', 'qr', etc.
  created_at       timestamptz not null default now()
);

create index if not exists ix_rsvp_event_user on rsvp (event_id, user_id);
create index if not exists ix_rsvp_referral_code on rsvp (referral_code);

-- =========
-- Orders & Payments
-- =========
create table if not exists ticket_order (
  id                   bigserial primary key,
  external_order_id    text,                        -- your app / Stripe order id
  event_id             bigint not null references venue_event(id) on delete cascade,
  user_id              bigint references app_user(id) on delete set null,
  promoter_id_hint     bigint references promoter(id) on delete set null, -- if known at checkout
  total_value          numeric(12,2) not null default 0,
  currency             text not null default 'USD',
  created_at           timestamptz not null default now(),
  unique (external_order_id)
);

create index if not exists ix_ticket_order_event on ticket_order (event_id);
create index if not exists ix_ticket_order_user on ticket_order (user_id);

create table if not exists payment (
  id                        bigserial primary key,
  order_id                  bigint not null references ticket_order(id) on delete cascade,
  stripe_payment_intent_id  text unique,        -- pi_*
  stripe_charge_id          text,               -- ch_*
  stripe_customer_id        text,               -- cus_* (denormalized for joins)
  stripe_account_id         text,               -- if using Connect
  card_fingerprint          text,
  card_last4                text,
  cardholder_name_raw       text,
  cardholder_name_norm      text,
  status                    text not null default 'succeeded',
  amount                    numeric(12,2) not null default 0,
  currency                  text not null default 'USD',
  created_at                timestamptz not null default now()
);

create index if not exists ix_payment_order on payment (order_id);
create index if not exists ix_payment_normname on payment (cardholder_name_norm);
create index if not exists ix_payment_cus on payment (stripe_customer_id);
create index if not exists ix_payment_acct on payment (stripe_account_id);

-- =========
-- Attribution (one row per order; can store winner + why)
-- =========
create table if not exists attribution (
  id                 bigserial primary key,
  order_id           bigint not null references ticket_order(id) on delete cascade,
  event_id           bigint not null references venue_event(id) on delete cascade,
  promoter_id        bigint references promoter(id) on delete set null,
  method             attribution_method not null,           -- enum
  confidence         numeric(5,2) not null default 1.00,    -- 0..1
  matched_on         jsonb,                                 -- detail (e.g., {"referral_code":"LEXI42"})
  created_at         timestamptz not null default now(),
  unique (order_id)                                        -- 1 winner per order
);

-- =========
-- Gatekeeper ingest (idempotent)
-- =========
create table if not exists events_ingest (
  id           bigserial primary key,
  source       text not null,                     -- 'meta', 'ga4', 'team_event_lock_ios', etc.
  event_name   text not null,
  user_key     text,
  ts_utc       timestamptz not null,
  dedupe_key   text not null,
  payload      jsonb not null,
  created_at   timestamptz not null default now(),
  unique (dedupe_key)
);

-- =========
-- Housekeeping triggers
-- =========
create or replace function set_updated_at()
returns trigger language plpgsql as $$
begin
  new.updated_at := now();
  return new;
end $$;

drop trigger if exists trg_app_user_u on app_user;
create trigger trg_app_user_u before update on app_user
for each row execute procedure set_updated_at();

drop trigger if exists trg_promoter_u on promoter;
create trigger trg_promoter_u before update on promoter
for each row execute procedure set_updated_at();

drop trigger if exists trg_promoter_identity_u on promoter_identity;
create trigger trg_promoter_identity_u before update on promoter_identity
for each row execute procedure set_updated_at();

drop trigger if exists trg_customer_identity_u on customer_identity;
create trigger trg_customer_identity_u before update on customer_identity
for each row execute procedure set_updated_at();

-- =========
-- Normalization helpers
-- =========
create or replace function norm_name(s text)
returns text language plpgsql immutable as $$
begin
  if s is null then return null; end if;
  return upper(regexp_replace(trim(s), '\s+', ' ', 'g'));
end $$;

-- optional backfill step; call from your app when inserting/updating:
-- update customer_identity set cardholder_name_norm = norm_name(cardholder_name_raw) where cardholder_name_norm is null;

-- =========
-- Views for reporting
-- =========
create or replace view v_promoter_revenue as
select
  a.promoter_id,
  p.display_name,
  sum(o.total_value) as gross_revenue,
  count(distinct a.order_id) as orders
from attribution a
join ticket_order o on o.id = a.order_id
left join promoter p on p.id = a.promoter_id
group by a.promoter_id, p.display_name;

create or replace view v_event_rollup as
select
  e.id as event_id,
  e.name as event_name,
  e.starts_at,
  count(distinct o.id) as orders,
  sum(o.total_value) as gross_revenue
from venue_event e
left join ticket_order o on o.event_id = e.id
group by e.id, e.name, e.starts_at;


create table if not exists dead_letter (
  id           bigserial primary key,
  kind         text not null,                -- 'meta', 'ga4', 'webhook', etc.
  payload      jsonb not null,
  error        text not null,
  attempts     int not null default 0,
  created_at   timestamptz not null default now()
);
create index if not exists ix_dead_letter_kind on dead_letter(kind);