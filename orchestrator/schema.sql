-- Шина состояния процесса оркестратора (проект Supabase: exkecvzxmlqkerrgngfp).
-- Уже применена; здесь — источник истины для пересоздания.

create table if not exists process_state (
  id integer primary key default 1 check (id = 1),
  value jsonb not null,
  updated_at timestamptz not null default now(),
  updated_by text not null default 'orchestrator'
);

create table if not exists process_events (
  id bigint generated always as identity primary key,
  kind text not null,
  payload jsonb,
  created_at timestamptz not null default now()
);

create table if not exists process_verdicts (
  id bigint generated always as identity primary key,
  mission_id text not null,
  card_id text not null,
  attempt integer not null default 1,
  verdict text not null check (verdict in ('pass','rework','dispute')),
  findings jsonb,
  evidence text,
  author text,
  created_at timestamptz not null default now()
);

grant all on process_state, process_events, process_verdicts to anon, authenticated;

-- Окно оркестратора опрашивает состояние по updated_at: без триггера
-- update сессии не двигал бы эту колонку и окно не заметило бы изменений.
create or replace function touch_updated_at() returns trigger as $$
begin
  new.updated_at = now();
  return new;
end;
$$ language plpgsql;

drop trigger if exists process_state_touch on process_state;
create trigger process_state_touch
  before update on process_state
  for each row execute function touch_updated_at();

-- Начальное состояние (если строки ещё нет)
insert into process_state (id, value, updated_by)
values (1, '{"phase":"idle","mission":null,"plan":null,"current":null,"attempt":1,"attempts_max":3,"log":[],"blocked_reason":null,"final":null}'::jsonb, 'init')
on conflict (id) do nothing;
