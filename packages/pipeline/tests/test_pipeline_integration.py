"""
Integration tests — verify backward-compatibility shim and cross-service imports.

No AI calls, no DB. Just verifies that the refactored modules wire together
correctly and that core.inference still exports everything it used to.
"""



class TestInferenceShimExports:
    """core.inference must still export every symbol that existed pre-v0.19.6."""

    def test_extract_symbols(self):
        from core.inference import (
            extract_text,
            compute_text_fingerprint,
            check_similarity,
            find_duplicates,
        )
        assert callable(extract_text)
        assert callable(compute_text_fingerprint)
        assert callable(check_similarity)
        assert callable(find_duplicates)

    def test_classify_symbols(self):
        from core.inference import (
            classify_document,
            triage_document,
            CLASSIFICATION_PROMPT,
        )
        assert callable(classify_document)
        assert callable(triage_document)
        assert isinstance(CLASSIFICATION_PROMPT, str)
        assert len(CLASSIFICATION_PROMPT) > 100

    def test_segment_symbols(self):
        from core.inference import (
            segment_into_passages,
            segment_pptx_into_passages,
        )
        assert callable(segment_into_passages)
        assert callable(segment_pptx_into_passages)

    def test_signal_symbols(self):
        from core.inference import (
            detect_node_signals,
            build_glossary_index,
            build_glossary_collection,
            route_glossary,
            NODE_DETECTION_PROMPT,
        )
        assert callable(detect_node_signals)
        assert callable(build_glossary_index)
        assert callable(build_glossary_collection)
        assert callable(route_glossary)
        assert isinstance(NODE_DETECTION_PROMPT, str)
        assert len(NODE_DETECTION_PROMPT) > 500

    def test_score_symbols(self):
        from core.inference import (
            extract_evidence_for_passage,
            generate_score_proposal,
            execute_analysis_run,
            MATRIX_TYPE_LABELS,
        )
        assert callable(extract_evidence_for_passage)
        assert callable(generate_score_proposal)
        assert callable(execute_analysis_run)
        assert isinstance(MATRIX_TYPE_LABELS, dict)
        assert "bt_cc" in MATRIX_TYPE_LABELS

    def test_anthropic_symbols(self):
        from core.inference import (
            _anthropic_post_with_retry,
            ANTHROPIC_API_URL,
            ANTHROPIC_MODEL,
        )
        assert callable(_anthropic_post_with_retry)
        assert "anthropic.com" in ANTHROPIC_API_URL
        assert "claude" in ANTHROPIC_MODEL.lower()

    def test_routed_entry_point_is_shared(self):
        """The shim and the package expose the same routed LLM entry point."""
        from core.inference import llm_call as shim_llm_call
        from core.pipeline import llm_call as package_llm_call
        from core.pipeline._anthropic import BACKEND_OLLAMA, _get_backend_config, llm_call

        assert shim_llm_call is llm_call and package_llm_call is llm_call
        assert BACKEND_OLLAMA == "ollama" and callable(_get_backend_config)

    def test_pipeline_package_exports_same_symbols(self):
        """core.pipeline exports must match core.inference exports (LLM access: llm_call only)."""
        import core.inference as inf
        import core.pipeline  as pip

        for symbol in [
            "extract_text", "classify_document", "triage_document",
            "segment_into_passages", "detect_node_signals",
            "build_glossary_index", "route_glossary",
            "execute_analysis_run", "llm_call",
        ]:
            assert hasattr(inf, symbol), f"core.inference missing {symbol}"
            assert hasattr(pip, symbol), f"core.pipeline missing {symbol}"


class TestNodeDetectionPromptInvariants:
    """The prompt must contain all mandatory sections (regression guard)."""

    def test_rejection_gate_present(self):
        from core.pipeline.signal_service import NODE_DETECTION_PROMPT
        assert "MANDATORY REJECTION GATE" in NODE_DETECTION_PROMPT

    def test_glossary_slot_present(self):
        from core.pipeline.signal_service import NODE_DETECTION_PROMPT
        assert "{glossary_json}" in NODE_DETECTION_PROMPT

    def test_glossary_instruction_present(self):
        from core.pipeline.signal_service import NODE_DETECTION_PROMPT
        assert "use by preference" in NODE_DETECTION_PROMPT
        assert "free inference" in NODE_DETECTION_PROMPT

    def test_ppsd_dimensions_documented(self):
        from core.pipeline.signal_service import NODE_DETECTION_PROMPT
        for dim in ("People", "Process", "System", "Data"):
            assert f"**{dim}**" in NODE_DETECTION_PROMPT

    def test_redaction_test_present(self):
        from core.pipeline.signal_service import NODE_DETECTION_PROMPT
        assert "REDACTION TEST" in NODE_DETECTION_PROMPT
