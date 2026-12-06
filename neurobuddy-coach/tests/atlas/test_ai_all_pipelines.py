"""AI analysis over all pipelines (owner request 2026-12-06 03:48Z): one section per pipeline plus a combined analysis."""
from backend.atlas import evidence, registry


def test_prompt_asks_for_every_pipeline_and_a_combined_analysis():
    p = evidence.PROMPT
    for pid in ('P01', 'P02', 'P03', 'P04', 'P05', 'P06', 'P07', 'P08', 'P09', 'P11'):
        assert f'## {pid} {registry.pipeline(pid)["name"]}' in p
    assert '## Combined analysis across pipelines' in p and 'P03-P09' not in p
    assert p.index('## P11') < p.index('## Combined') < p.index('## Follow-up')
    assert 'WHEN each finding was measured' in p


def test_ai_sections_are_placed_under_their_pipeline():
    md = ('## Athlete and evidence scope\nScope text.\n## P01 Physiological\nP01 text.\n### detail\nmore\n'
          '## P05 Recovery and readiness\nP05 text.\n## Combined analysis across pipelines\nCombined text.\n'
          '## Follow-up and traceability\nFollow text.')
    pre, parts = evidence.split_sections(md)
    assert pre == '' and parts['P01'].startswith('P01 text.') and '### detail' in parts['P01']
    assert parts['combined analysis across pipelines'] == 'Combined text.'
    sec = evidence.section_skeleton()
    rep = {'report_id': 'r1', 'pipeline_id': 'P01', 'module_id': 'hrv', 'title': 'HRV', 'role': 'comparison'}
    sec['P01']['reports'].append(rep)
    sec['P05']['reports'].append({**rep, 'pipeline_id': 'P05', 'report_id': 'r5'})
    package = {'athlete': {'id': 'a', 'name': 'A'}, 'team': {'id': 't', 'name': 'T'}, 'generated_at': 'now', 'reports': ['r1', 'r5'],
               'excluded': [], 'missing_pipelines': [], 'counts': {'deviations': 0, 'within_range': 0, 'descriptive': 0},
               'sections': [sec[p] for p in evidence.SECTION_ORDER], 'evidence_hash': 'h'}
    html = evidence.render_ai_report('rid', package, {'analysis_markdown': md, 'model': 'm'}, [])
    assert html.index('P01 Physiological') < html.index('P01 text.') < html.index('P05 Recovery') < html.index('P05 text.')
    assert html.index('P05 text.') < html.index('Combined analysis across pipelines (AI)') < html.index('Combined text.')
    # unstructured AI text is still shown whole
    html2 = evidence.render_ai_report('rid', package, {'analysis_markdown': 'just text', 'model': 'm'}, [])
    assert 'AI interpretation' in html2 and 'just text' in html2


def test_cut_off_answer_is_flagged_and_prompt_limits_length():
    from backend.atlas import evidence
    assert 'MUST\nreach and complete the combined analysis' in evidence.PROMPT
    pkg = {'athlete': {'id': 'a', 'name': 'A'}, 'team': {'id': 't', 'name': 'T'}, 'generated_at': 'x', 'reports': [],
           'excluded': [], 'missing_pipelines': [], 'counts': {'deviations': 0, 'within_range': 0, 'descriptive': 0},
           'sections': [], 'evidence_hash': 'h', 'prompt_version': 'p', 'schema_version': 's'}
    cut = evidence.render_ai_report('rid', pkg, {'analysis_markdown': '## P01 Physiological\ntext', 'truncated': True}, [])
    ok = evidence.render_ai_report('rid', pkg, {'analysis_markdown': '## P01 Physiological\ntext', 'truncated': False}, [])
    assert 'was cut off' in cut and 'was cut off' not in ok
