-- Alpaca Net +3% Probability Scanner v2.0.0
-- Upgrade from the SIP REST-only live scanner v1.2.0.
-- Preserves all jobs, alerts, outcomes and storage objects.

begin;

alter table public.live_scanner_runtime
  add column if not exists model_version text,
  add column if not exists model_training_observations integer not null default 0,
  add column if not exists model_training_dates integer not null default 0,
  add column if not exists trade_grade_alerts_today integer not null default 0,
  add column if not exists watch_candidates_today integer not null default 0,
  add column if not exists calibration_status text,
  add column if not exists calibration_requested_at timestamptz,
  add column if not exists calibration_completed_at timestamptz;

alter table public.live_signal_alerts
  add column if not exists trigger_name text,
  add column if not exists target_net_pct double precision,
  add column if not exists cost_buffer_pct double precision,
  add column if not exists gross_target_pct double precision,
  add column if not exists predicted_success_probability double precision,
  add column if not exists probability_lower_bound double precision,
  add column if not exists expected_net_return_pct double precision,
  add column if not exists probability_loss_5pct double precision,
  add column if not exists effective_sample_size double precision,
  add column if not exists training_observation_count integer,
  add column if not exists training_distinct_dates integer,
  add column if not exists confidence_grade text,
  add column if not exists decision text not null default 'research'
    check (decision in ('trade','watch','research','calibration','reject')),
  add column if not exists decision_reasons jsonb not null default '[]'::jsonb,
  add column if not exists model_version text,
  add column if not exists position_size_gbp double precision,
  add column if not exists expected_profit_gbp double precision,
  add column if not exists displayed_ask_notional_usd double precision,
  add column if not exists spread_bps double precision,
  add column if not exists security_eligible boolean;

create index if not exists live_signal_alerts_decision_date_idx
  on public.live_signal_alerts(decision, trade_date desc, scan_type, rank);

alter table public.live_signal_outcomes
  add column if not exists entry_at timestamptz,
  add column if not exists entry_price double precision,
  add column if not exists entry_source text,
  add column if not exists target_net_pct double precision,
  add column if not exists cost_buffer_pct double precision,
  add column if not exists gross_target_pct double precision,
  add column if not exists gross_target_price double precision,
  add column if not exists stop_loss_pct double precision,
  add column if not exists stop_price double precision,
  add column if not exists target_hit boolean,
  add column if not exists first_target_hit_at timestamptz,
  add column if not exists stop_hit boolean,
  add column if not exists first_stop_hit_at timestamptz,
  add column if not exists simulated_exit_at timestamptz,
  add column if not exists simulated_exit_price double precision,
  add column if not exists simulated_exit_reason text,
  add column if not exists gross_return_pct double precision,
  add column if not exists net_return_pct double precision,
  add column if not exists success_net_target boolean,
  add column if not exists loss_5pct boolean,
  add column if not exists eligible_for_model boolean,
  add column if not exists model_exclusion_reason text;

create index if not exists live_signal_outcomes_model_idx
  on public.live_signal_outcomes(eligible_for_model, trade_date, scan_type)
  where status = 'completed';
create index if not exists live_signal_outcomes_target_idx
  on public.live_signal_outcomes(success_net_target, trade_date desc)
  where status = 'completed';

create table if not exists public.live_calibration_requests (
  id uuid primary key default gen_random_uuid(),
  lookback_days integer not null default 30 check (lookback_days between 1 and 60),
  status text not null default 'queued'
    check (status in ('queued','running','completed','failed','cancelled')),
  stage text not null default 'queued',
  jobs_created integer not null default 0,
  retry_count integer not null default 0,
  cancel_requested boolean not null default false,
  last_error text,
  created_at timestamptz not null default now(),
  started_at timestamptz,
  heartbeat_at timestamptz,
  completed_at timestamptz
);

create index if not exists live_calibration_requests_status_idx
  on public.live_calibration_requests(status, created_at);

alter table public.live_calibration_requests enable row level security;

create or replace function public.claim_next_live_calibration_request()
returns setof public.live_calibration_requests
language plpgsql
security definer
set search_path = public
as $$
declare
  v_id uuid;
begin
  select id into v_id
  from public.live_calibration_requests
  where status = 'queued' and cancel_requested = false
  order by created_at asc
  for update skip locked
  limit 1;

  if v_id is null then
    return;
  end if;

  return query
  update public.live_calibration_requests
     set status = 'running',
         stage = 'loading_market_calendar',
         started_at = coalesce(started_at, now()),
         heartbeat_at = now(),
         last_error = null
   where id = v_id and status = 'queued'
   returning *;
end;
$$;

revoke all on function public.claim_next_live_calibration_request() from public, anon, authenticated;
grant execute on function public.claim_next_live_calibration_request() to service_role;

-- Legacy v1.x outcome summaries did not preserve whether a +3.5% target
-- occurred before a -5% stop, and legacy pre-open rows also used the 14:00
-- price rather than a post-open entry. Keep them for reporting but exclude
-- them from the v2 probability model. The calibration bootstrap recomputes
-- clean v2 observations from minute bars.
update public.live_signal_outcomes
set eligible_for_model = false,
    model_exclusion_reason = case
      when scan_type = 'preopen' then 'legacy_preopen_entry_basis_not_post_open'
      else 'legacy_outcome_lacks_target_stop_ordering'
    end
where status = 'completed'
  and eligible_for_model is null;

update public.live_signal_alerts
set trigger_name = case scan_type when 'preopen' then 'preopen_activity_liquidity_volatility' else 'midday_return_from_prior_close' end,
    target_net_pct = coalesce(target_net_pct, 3.0),
    cost_buffer_pct = coalesce(cost_buffer_pct, 0.5),
    gross_target_pct = coalesce(gross_target_pct, 3.5),
    decision = case when trade_date < current_date then 'research' else decision end,
    model_version = coalesce(model_version, 'legacy_unscored')
where trigger_name is null or target_net_pct is null;

update public.live_scanner_runtime
set version = '2.0.0',
    worker_status = 'upgrade_pending',
    model_version = 'empirical_knn_v1',
    calibration_status = 'not_started',
    last_error = null,
    heartbeat_at = now()
where id = 1;

commit;
