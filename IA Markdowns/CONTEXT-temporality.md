# CONTEXT — Times of a signal (TIF timeline)

Decided with Pascal on 17 November 2026. Code: `core/temporal.py`,
`packages/documents/services/temporal_service.py`, migration `m099_temporality`.

## 1. The four times

| Time | Meaning | Where |
|---|---|---|
| Knowledge | When STRADA learned it (upload, extraction). Audit only. | `created_at` |
| Statement | When the author wrote it — the document's date or revision. The point of view. | `Signal.stated_on` (from `ProjectDocument.document_date`) |
| Validity | What the signal is about: an event (one date) or a period. | `Signal.valid_from` / `valid_to`, `valid_source` |
| Position | Past / present / future. Never stored: computed. | `temporality` = the author's view when writing; `core.temporal.position()` = today |

Dates keep their precision: `YYYY`, `YYYY-QN`, `YYYY-HN`, `YYYY-MM`, `YYYY-MM-DD`.

Validity sources: `stated` (the passage), `document_coverage` (the period the document covers),
`document_date` (the document's own date), `analyst`, `observed` (an event STRADA saw in its own data).

## 2. Rules

1. **An undated signal cannot be taken into account.** It cannot be validated and never enters the TIF.
   It gets a date from its passage, its document (also when the document is dated later) or the analyst.
2. **Setting an undated signal aside is final and must be knowing.** Before confirming, the analyst sees
   the open decision cases, causal-tree nodes (root cause flagged), active tensions and DC history entries
   resting on it, gives a reason and ticks an acknowledgement. The cases are told (note on the causal
   nodes, audit entry, discovery drift when the case is monitored). Status `set_aside`.
3. **Expired promise** = a validated `planned` signal whose validity is over.
   - Linked to a realization that relies on a DC (`DCRELink.reliance` required/helpful) → tension
     `kind = expired_promise` on each such DC: announced vs. observed. Severity: high on a critical path,
     medium when required, low when helpful.
   - Otherwise → proposed "expired without effect"; the analyst confirms (temporal status `expired`) or
     re-dates the promise.
   Scanned when the TIF dashboard opens and by the daily drift sweep.
4. **The TIF reads the organisation's timeline.** Signals are placed by validity (decisions by their
   statement date); DC history by `effective_on` (latest validity of the signals behind the change),
   else `changed_at`.

## 3. Collections (corpus runs)

A collection is what was **written** during its period. A document goes to the collection in which it
was written and to that one only; its covered period dates its signals. The planner
(`collection_planner_service`, page *Plan collections*) proposes collections by year, half-year or
quarter of writing; the Corpus Run launch refuses undated documents and documents of another collection.

## 4. Document versions

The analyst links a document to the earlier version it replaces (STRADA proposes candidates, never
links alone; issues of a periodic series are not versions). The earlier version's current signals are
superseded as of the newer version's writing date (`superseded_on`); their validity is untouched, so
their history stands on the timeline. Unlinking restores them. Each version stays in its own collection.

## 5. TIF timeline

Page *TIF timeline* (`timeline_service.build_dc_timeline`): per DC, signals over their validity with a
tick at their statement date, DC history at `effective_on`, collections, decisions and today.

## 6. Not done

- Inference has not been tested against a real LLM: check how often passages state a period.
