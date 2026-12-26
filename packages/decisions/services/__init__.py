"""
Decisions package services.

WP6 Session A — Option Generator:
  from packages.decisions.services.option_generator_service import (
      generate_options, get_option_context, detect_conflicts,
      mark_no_option, get_options_for_case, summarise_option,
  )

WP6 Session B — EUF Pipeline:
  from packages.decisions.services.euf_service import (
      run_euf_pipeline, run_euf_pipeline_for_case,
      compute_eligibility, compute_usability, compute_feasibility,
      summarise_euf,
  )

WP7 — Pareto Front & AI Policy Profile:
  from packages.decisions.services.pareto_service import (
      compute_pareto_front, propagate_ai_policy,
      get_pareto_summary, summarise_pareto,
  )
"""

# WP9 — HITL Validation Workflow:
#   from packages.decisions.services.validation_service import (
#       validate_case, can_validate,
#       get_validation_history, get_pending_validations,
#   )

# WP12 — Platform Hardening & Explainability:
#   from packages.decisions.services.traceability_service import (
#       get_forward_chain, get_reverse_chain,
#       get_full_chain, get_artefact_consumption_report,
#   )
