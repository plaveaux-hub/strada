# CONTEXT — Realization plan, effects, roadmap (v0.66.5 + m086–m089)

Read this before touching `re_plan_service`, `re_effect_service`, `re_ai_service`, `re_followup_service`,
the "Plan" panel of `web/templates/nodes/detail.html`, the capability roadmap page or the ExCom "Realizations" tab.

## Model
| Table | Role |
|---|---|
| `dc_re_links` (m085) | DC↔RE link: `reliance` (required/helpful) + `criticality` (only with required) · `dc_action` (creation/rescoping/evolution/decommission) · `ownership`. `contribution_type` is legacy, read only through `dc_re_link_service.effective_fields()`. |
| `re_plans` (m086, m089) | One per RE: lifecycle, grain, baseline/forecast labels + derived dates, currency, build budget, running cost (one amount over 3 or 5 years + source), per-RE slippage tolerance, `approved_at`, `delivered_at`. |
| `re_plan_revisions` (m086) | Every plan change with source and reason. |
| `re_effects` (m087) | Effect of an RE on an L1/L2/L3 node, per PPSD dimension; revisions are rows (`superseded_at`); baseline frozen at approval; verification columns. |
| `re_ai_proposals` (m088) | AI suggestions (links/effects/dates/slippage) + human decision. |
| `re_running_cost_actuals` (m089) | Actual running cost per calendar year. |
Strategic period = company parameter `org.strategic_period` (start year + 3/5/10 years), STRADA admin only.

## Rules that must not be broken
1. Lifecycle: proposed → approved → in_delivery → delivered → effect_verified, plus on_hold / cancelled. Approval needs dates and freezes the baseline (plan and effects). `effect_verified` needs every current effect verified.
2. Before approval a date change replaces the plan; after approval it moves the forecast only.
3. Budget: build and running cost are separate; the running cost keeps counting after delivery; currencies are never summed silently.
4. An effect on L1/L2 covers the nodes below and never writes a child DC indicator. Nothing in this module writes a DC state indicator.
5. The human has the final word: the analyst's DC state indicator is shown before the derived value; the verified level is the analyst's.
6. Dependency-aware tolerance and at-risk flags are arithmetic (no AI). Notifications once per distinct situation.
7. AI: only `llm_call()`; proposals need a literal quote in the evidence, confidence capped by evidence tier, never applied without an analyst decision; slippage proposals move the forecast of an approved RE only; scheduling is never delegated to the AI.
8. Writes: `get_project_role()` in {admin, analyst}; strategic period: STRADA admin.
9. `ProjectNotification` columns are `recipient_id`, `object_type`, `object_id`, `read_at` — a test scans every call.

## Entry points
- API (`packages/matrices/api/v1.py`): `/realizations/{id}/plan` (+ `/transition`, `/revisions`), `/effects`, `/ai/propose`, `/ai/proposals`, `/ai-proposals/{id}/accept|reject`, `/ai-proposals/stats`, `/effects/{id}/verify`, `/realizations/{id}/verification`, `/running-cost-actual`, `/running-cost-follow-up`, `/dc-plan/{dc}`, `/capability-roadmap`, `/re-dependencies`, `/re-portfolio`, `/strategic-period`.
- Pages: realization sheet (plan, effects, AI proposals, after delivery), `/projects/{id}/capability-roadmap`, ExCom tab 7.
- Tests: `test_re_plan.py`, `test_re_effects.py`, `test_re_ai.py`, `test_re_followup.py`, `test_dc_re_link.py`.

## Not done
PDF/PPTX ExCom exports of the realization tab; upstream PMO sync (ticket connectors); analyst override store for derived DC roadmap/budget beyond the existing DC state indicators.
