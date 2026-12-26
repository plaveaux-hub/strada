"""Q-18: the matrix cell loop was compacted (row and column attributes rendered once, whitespace
trimmed). Every attribute and state the page scripts rely on must still be emitted."""
import re

from core.models import Project, ProjectEdge, ProjectNode

X = {"X-Requested-With": "XMLHttpRequest"}


def _cell(html, src, tgt):
    for td in re.findall(r'<td class="matrix-cell.*?</td>', html, flags=re.S):
        if f'data-src-id="{src}"' in td and f'data-tgt-id="{tgt}"' in td:
            return td
    raise AssertionError(f"cell {src}->{tgt} not rendered")


def test_cells_keep_their_attributes_states_and_stay_small(auth_client, db_session):
    p = Project(name="Cells")
    db_session.add(p)
    db_session.commit()
    bt = ProjectNode(project_id=p.id, level="business_target", name='Grow "A&B"', status="validated")
    cc1 = ProjectNode(project_id=p.id, level="critical_capability", name="Pricing", status="validated")
    cc2 = ProjectNode(project_id=p.id, level="critical_capability", name="Claims", status="validated")
    bp = ProjectNode(project_id=p.id, level="business_process", name="Quote", status="validated")
    db_session.add_all([bt, cc1, cc2, bp])
    db_session.commit()
    db_session.add_all([
        ProjectEdge(project_id=p.id, matrix_type="IMP", source_type="project_node", source_id=str(bt.id),
                    target_type="project_node", target_id=str(cc1.id), impact="critical", stale=True),
        ProjectEdge(project_id=p.id, matrix_type="ICT", source_type="project_node", source_id=str(cc1.id),
                    target_type="project_node", target_id=str(bp.id), impact="some_value",
                    current_level="basic", target_level="leading"),
    ])
    db_session.commit()

    html = auth_client.get(f"/projects/{p.id}/matrix/bt_cc", headers=X).text
    scored = _cell(html, bt.id, cc1.id)
    assert "cell-critical" in scored and "cell-stale" in scored and ">Critical<" in scored
    for attr in ('data-src-type="project_node"', 'data-tgt-type="project_node"', f'data-col-id="{cc1.id}"',
                 'data-src-name="Grow &#34;A&amp;B&#34;"', 'data-tgt-name="Pricing"', "data-level="):
        assert attr in scored, attr
    empty = _cell(html, bt.id, cc2.id)
    assert '<div class="cell-missing">?</div>' in empty and "cell-critical" not in empty and "data-pending" not in empty
    assert len(empty) < 420                      # was ~620 bytes of mostly indentation

    levels = _cell(auth_client.get(f"/projects/{p.id}/matrix/cc_bp", headers=X).text, cc1.id, bp.id)
    assert "cell-some" in levels and ">Some<" in levels
    # a cell shows where the organisation stands today and the level wanted for the future
    assert 'cell-mat-label basic">B<' in levels and 'cell-mat-label leading">L<' in levels
