-- Outbox table: one row per (event, sink)
create table if not exists outbox (
  id                bigserial primary key,
  event_id          text not null,
  sink              text not null,             -- e.g., 'http_partner', 'warehouse'
  key               text not null,             -- idempotency key: "<event_id>:<sink>"
  payload           jsonb not null,            -- full safe event (post-privacy)
  status            text not null default 'pending',  -- pending|delivering|done|failed
  attempt           int  not null default 0,
  next_attempt_at   timestamptz not null default now(),
  last_error        text,
  created_at        timestamptz not null default now(),
  updated_at        timestamptz not null default now(),
  unique (key)
);

create index if not exists idx_outbox_status_next
  on outbox (status, next_attempt_at);

-- Dead letter queue for permanent failures
create table if not exists outbox_dlq (
  id                bigserial primary key,
  event_id          text not null,
  sink              text not null,
  key               text not null,
  payload           jsonb not null,
  attempts          int  not null,
  error             text,
  failed_at         timestamptz not null default now(),
  incident          text  -- optional tag e.g., "INC-4821"
);