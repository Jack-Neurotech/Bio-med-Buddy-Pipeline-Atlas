/* Pipeline Atlas front end: three top-level tabs (Pipeline Atlas, Reports, AI Analysis).
   The Neuro-Buddy EEG workspace (app.js + shelf-ui.js) is pipeline P02 and keeps its own views.
   Drag objects carry only stable IDs and type descriptors, never file bytes or tokens. */
(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const MIME = 'application/x-api-workspace-object';
  const EEG_TABS = ['library', 'analysis', 'advanced'];
  const ATLAS_VIEWS = ['atlas', 'pipeline', 'reports', 'ai'];
  const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const num = v => v === null || v === undefined || Number.isNaN(v) ? '–' : (typeof v === 'number' ? Number(v.toPrecision(4)).toString() : String(v));
  const STORE = 'atlas.last';
  const LIVE = ['implemented', 'existing', 'fixture', 'reference'];
  const RUNNABLE = ['implemented', 'fixture'];
  const STATUS_TEXT = {implemented: '', existing: '', fixture: ' (synthetic fixture data only)', reference: ' (reference view)', planned: ' (planned)', deferred: ' (deferred)'};
  const st = {
    pipelines: [], pipeline: null, module: null, directory: {teams: []}, target: null, validation: null, job: null,
    reports: null, aiItems: [], aiPackages: null, aiStatus: null,
    last: (() => { try { return JSON.parse(localStorage.getItem(STORE) || '{}'); } catch { return {}; } })(),
  };
  const remember = patch => { Object.assign(st.last, patch); try { localStorage.setItem(STORE, JSON.stringify(st.last)); } catch {} };

  async function api(path, options = {}) {
    let res;
    try { res = await fetch('/api' + path, {cache: 'no-store', ...options}); }
    catch (e) { throw new Error('Cannot reach the local server. ' + e.message); }
    const body = await res.json().catch(() => null);
    if (!res.ok) {
      const d = body?.detail;
      const msg = typeof d === 'string' ? d : d?.message ? [d.message, ...(d.reasons || [])].join(' ') : `Request failed (${res.status})`;
      const err = new Error(msg); err.status = res.status; err.detail = d; throw err;
    }
    return body;
  }
  const post = (path, obj) => api(path, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(obj)});
  function notify(message, type = 'normal') { const el = $('global-banner'); el.textContent = message; el.className = 'banner' + (type === 'error' ? ' error' : type === 'success' ? ' success' : ''); el.hidden = false; }
  async function safe(fn) { try { await fn(); } catch (e) { notify(e.message, 'error'); console.error(e); } }
  const statusClass = s => ({'Ready': 'ready', 'Report ready': 'ready', 'completed': 'ready', 'Failed': 'fail', 'failed': 'fail', 'Needs files': 'warn', 'interrupted': 'warn'}[s] || '');
  const badge = s => `<span class="status ${statusClass(s)}">${esc(String(s).replaceAll('_', ' '))}</span>`;

  // ------------------------------------------------------------------ routing
  function hideAll() {
    for (const v of ATLAS_VIEWS) $('view-' + v).hidden = true;
    for (const v of EEG_TABS) $('view-' + v).hidden = true;
    $('eeg-subnav').hidden = true;
  }
  function setNav(view) { document.querySelectorAll('[data-view]').forEach(b => b.classList.toggle('active', b.dataset.view === view)); }
  function showEEG() {  // called by app.js navigate() after it shows its own view
    for (const v of ATLAS_VIEWS) $('view-' + v).hidden = true;
    $('eeg-subnav').hidden = false; setNav('atlas');
    remember({pipeline: 'P02', module: 'eeg'});
  }
  function route() {
    const h = location.hash.slice(1) || 'atlas';
    if (EEG_TABS.includes(h)) return;  // app.js owns these
    const [view, pid, mid] = h.split('/');
    hideAll();
    $('global-banner').hidden = true;
    if (view === 'pipeline' && pid) {
      const p = st.pipelines.find(x => x.id === pid);
      const m = p && (p.modules.find(x => x.id === mid) || p.modules.find(x => x.id === st.last.module) || p.modules[0]);
      if (m?.id === 'eeg') { location.hash = '#library'; return; }
      setNav('atlas'); $('view-pipeline').hidden = false;
      if (p) safe(() => openPipeline(p, m));
      return;
    }
    if (view === 'reports') { setNav('reports'); $('view-reports').hidden = false; safe(loadReports); return; }
    if (view === 'ai') { setNav('ai'); $('view-ai').hidden = false; safe(loadAI); return; }
    setNav('atlas'); $('view-atlas').hidden = false; safe(loadAtlas);
  }
  document.querySelectorAll('[data-view]').forEach(b => b.addEventListener('click', () => { location.hash = '#' + b.dataset.view; }));
  window.addEventListener('hashchange', route);

  // ------------------------------------------------------------------ atlas grid
  async function loadPipelines() { st.pipelines = (await api('/v3/pipelines')).pipelines; return st.pipelines; }
  async function loadAtlas() {
    await loadPipelines();
    const shown = st.pipelines.filter(p => !p.hidden);
    const total = shown.reduce((n, p) => n + p.reports, 0);
    $('atlas-summary').textContent = `${shown.length} pipelines · ${total} report(s)`;
    $('atlas-grid').innerHTML = shown.map(p => {
      const live = p.modules.filter(m => LIVE.includes(m.status));
      const runStatus = p.reports ? 'Report ready' : p.datasets ? 'Ready' : 'No data';
      return `<article class="atlas-card${live.length ? '' : ' atlas-card-planned'}">
        <a class="atlas-card-link" href="#pipeline/${p.id}" aria-label="Open ${esc(p.id)} ${esc(p.name)}"></a>
        <div class="atlas-card-head"><span class="atlas-num">${esc(p.id.slice(1))}</span><div><h3>${esc(p.name)}</h3><p>${esc(p.scope)}</p></div></div>
        <div class="atlas-modules">${p.modules.map(m => `<a href="#pipeline/${p.id}/${m.id}" class="atlas-module atlas-${esc(m.status)}" title="${esc(m.status)}">${esc(m.name)}</a>`).join('')}</div>
        <div class="atlas-card-foot">${badge(live.length ? runStatus : 'planned')}<small>${p.datasets} dataset(s) · ${p.reports} report(s)</small></div>
      </article>`;
    }).join('');
  }

  // ------------------------------------------------------------------ pipeline workspace
  async function openPipeline(p, m) {
    if (!st.pipelines.length) await loadPipelines();
    p = st.pipelines.find(x => x.id === p.id); m = p.modules.find(x => x.id === m.id);
    st.pipeline = p; st.module = m; remember({pipeline: p.id, module: m.id});
    $('pipeline-crumbs').innerHTML = `<a href="#atlas">Pipeline Atlas</a><span aria-hidden="true">/</span><a href="#pipeline/${p.id}">${esc(p.id)} ${esc(p.name)}</a><span aria-hidden="true">/</span><strong>${esc(m.name)}</strong>`;
    $('pipeline-eyebrow').textContent = `PIPELINE ATLAS / ${p.id} ${p.name.toUpperCase()}`;
    $('pipeline-title').textContent = `${p.name} · ${m.name}`;
    $('pipeline-scope').textContent = p.scope;
    $('module-select').innerHTML = p.modules.map(x => `<option value="${esc(x.id)}" ${x.id === m.id ? 'selected' : ''}>${esc(x.name)}${esc(STATUS_TEXT[x.status] ?? ' (' + x.status + ')')}</option>`).join('');
    $('pipeline-sources').innerHTML = (m.providers || []).map(pr => `<div class="atlas-source atlas-${esc(pr.status)}"><strong>${esc(pr.name)}</strong><small>${esc(pr.kind.replace('_', ' '))} · ${esc(pr.status)}</small></div>`).join('')
      || (m.references ? `<div class="atlas-source atlas-reference"><strong>Source: ${esc(m.references)}</strong><small>reference view · not recalculated</small></div>` : '<div class="atlas-source atlas-planned"><strong>No data source connected yet</strong><small>Sources appear here when this sub-pipeline is built.</small></div>');
    const usable = RUNNABLE.includes(m.status) && m.id !== 'ai_analysis';
    $('pipeline-workspace').hidden = !usable;
    $('pipeline-planned').hidden = usable;
    if (m.status === 'reference') { await renderReference(p, m); return; }
    if (!usable) {
      const all = (await api(`/v3/providers?pipeline_id=${p.id}&module_id=${m.id}`)).providers;
      $('pipeline-planned').innerHTML = m.id === 'ai_analysis'
        ? `<h2>${esc(m.name)}</h2><p>P10 uses reports, not raw data. Open <a href="#ai">AI Analysis</a> to select reports and build the evidence package.</p>`
        : `<div class="eyebrow">${esc(m.status.toUpperCase())}</div><h2>${esc(m.name)} is not built yet</h2><p>This sub-pipeline is listed so the atlas is complete. It has no parser or calculations yet, so nothing can be imported or processed here. No placeholder results are shown.</p>`
          + (all.length ? '<h3>Planned sources and their requirements</h3><ul>' + all.map(x => `<li><strong>${esc(x.name)}</strong>: ${esc(x.requirements || x.note || x.status)}</li>`).join('') + '</ul>' : '');
      return;
    }
    renderSettings();
    clearTarget();
    await loadDirectory();
    if (st.pending && st.pending.module_id === m.id) { const o = st.pending; st.pending = null; await chooseTarget(o); }
  }
  $('module-select').addEventListener('change', e => { location.hash = `#pipeline/${st.pipeline.id}/${e.target.value}`; });

  const HRV_SETTINGS = [
    {id: 'protocol', label: 'Protocol', type: 'text', default: 'resting', help: 'Only shelves with the same protocol are compared'},
    {id: 'rr_unit', label: 'RR unit', type: 'select', default: 'auto', options: [{value: 'auto', label: 'Auto-detect'}, {value: 'ms', label: 'Milliseconds'}, {value: 's', label: 'Seconds'}]},
    {id: 'window_start_s', label: 'Window start (s)', type: 'number', default: 0, min: 0, step: 1},
    {id: 'window_s', label: 'Window length (s, 0 = whole record)', type: 'number', default: 300, min: 0, step: 1},
    {id: 'threshold_sd', label: 'Flag threshold (± SD)', type: 'select', default: 3, options: [2, 2.5, 3, 3.5].map(v => ({value: v, label: `±${v} SD`})), help: 'Configurable working hypothesis, not a validated cut-off'},
  ];
  const HRV_HELP = "HRV: RMSSD, SDNN, pNN50, mean NN and mean heart rate from normal-to-normal intervals; LF and HF power (spline + Welch) for 120-600 s windows only. Inputs: beat annotations, RR tables or raw ECG (beats detected with NeuroKit2). A comparison needs at least 2 ready baseline shelves (more are all used) and exactly 1 testing shelf, with the same protocol; flags use the athlete's own baseline (±3 SD, configurable). PhysioNet nsr2db records are about 24 h long: pick a comparable window, for example 300 s.";
  const moduleSettings = () => st.module.id === 'hrv' ? HRV_SETTINGS : (st.module.adapter?.settings || []);
  const settingKey = id => `${st.pipeline.id}/${st.module.id}/${id}`;
  function renderSettings() {
    const ad = st.module.adapter || {};
    const saved = st.last.settings || {};
    const fields = moduleSettings().map(f => {
      const v = saved[settingKey(f.id)] ?? (f.id === 'protocol' && st.module.id === 'hrv' ? st.last.protocol : undefined) ?? f.default;
      const input = f.type === 'select'
        ? `<select id="set-${esc(f.id)}" data-setting="${esc(f.id)}">${f.options.map(o => `<option value="${esc(o.value)}" ${String(o.value) === String(v) ? 'selected' : ''}>${esc(o.label)}</option>`).join('')}</select>`
        : `<input id="set-${esc(f.id)}" data-setting="${esc(f.id)}" ${f.type === 'number' ? `type="number" step="${esc(f.step ?? 'any')}" ${f.min !== undefined ? `min="${esc(f.min)}"` : ''}` : 'maxlength="40"'} value="${esc(v)}">`;
      return `<label class="field" ${f.help ? `title="${esc(f.help)}"` : ''}>${esc(f.label)}${input}</label>`;
    }).join('');
    const help = st.module.id === 'hrv' ? HRV_HELP
      : `${ad.synthetic_only ? 'No verified real dataset exists for this sub-pipeline yet: use the labelled synthetic fixtures to test it, or upload your own export. Reports made from fixtures are marked SYNTHETIC. ' : ''}A comparison needs ${ad.min_baseline_shelves} ready baseline shelf(s) with the same protocol and at least ${ad.metrics?.[0]?.min_sessions ?? 2} valid baseline sessions per metric; otherwise the baseline reads "building" and nothing is flagged. Flags use the athlete's own baseline (±3 SD, a configurable working hypothesis).`;
    $('atlas-settings').innerHTML = `<div class="atlas-settings-grid">${fields}</div><p class="helper">${esc(help)}</p>`;
    $('atlas-settings').querySelectorAll('[data-setting]').forEach(el => el.addEventListener('change', () => {
      const all = {...(st.last.settings || {})};
      all[settingKey(el.dataset.setting)] = el.value;
      remember({settings: all, ...(el.dataset.setting === 'protocol' && st.module.id === 'hrv' ? {protocol: el.value} : {})});
      safe(revalidate);
    }));
  }
  const params = () => {
    const out = {};
    for (const f of moduleSettings()) { const el = $('set-' + f.id); if (el) out[f.id] = f.type === 'number' ? +el.value : el.value; }
    return out;
  };

  async function renderReference(p, m) {
    const d = await api(`/v3/references?pipeline_id=${p.id}&module_id=${m.id}`);
    const src = st.pipelines.find(x => x.id === d.source.pipeline_id);
    const srcMod = src?.modules.find(x => x.id === d.source.module_id);
    const byAthlete = {};
    for (const r of d.reports) (byAthlete[r.athlete_name || r.athlete_id] ||= []).push(r);
    $('pipeline-planned').innerHTML = `<div class="eyebrow">REFERENCE VIEW · NOT RECALCULATED</div><h2>${esc(m.name)}</h2>
      <p>These observations come from <a href="#pipeline/${esc(d.source.pipeline_id)}/${esc(d.source.module_id)}">${esc(d.source.pipeline_id)} ${esc(src?.name || '')} / ${esc(srcMod?.name || d.source.module_id)}</a>. They are shown here, filed under this pipeline in Reports, and counted once in AI evidence (under ${esc(d.source.pipeline_id)}). To add data, import it in the source pipeline.</p>
      ${Object.entries(byAthlete).map(([name, reps]) => `<h3>${esc(name)}</h3>${reps.map(r => `<div class="report-meta"><p><strong>${esc(r.title)}</strong> · ${esc(r.role)} · measured ${esc(r.measurement_date || 'not recorded')} · quality ${esc(r.quality || '–')}</p>
        <p>${r.observations.map(o => `${esc(o.label)} ${esc(num(o.value))} ${esc(o.unit)} (${esc(String(o.flag).replaceAll('_', ' '))})`).join(' · ') || 'No numeric observations.'}</p>
        <a class="secondary-button small-btn" href="${esc(r.html_url)}" target="_blank" rel="noopener">Open source report</a></div>`).join('')}`).join('') || '<p class="helper">No source reports yet.</p>'}`;
  }

  async function loadDirectory() {
    st.directory = await api(`/v3/directory?pipeline_id=${st.pipeline.id}`);   // every part of the pipeline
    st.checkins = parts().some(m => m.adapter?.entry_form === 'checkin') ? await api('/v3/checkins?module_id=checkin').catch(() => null) : null;
    renderTree();
    watchCheckins();
  }
  const dragAttr = obj => `draggable="true" data-drag='${esc(JSON.stringify(obj))}'`;
  function renderTree() {
    const q = ($('atlas-search').value || '').toLowerCase();
    const match = s => !q || s.toLowerCase().includes(q);
    const teams = st.directory.teams;
    if (!teams.length) { $('atlas-tree').innerHTML = '<div class="library-receiver"><strong>Your directory starts here</strong><p>Create a Team, add an Athlete, then add Baseline or Testing shelves and import data. Teams and athletes are shared by every pipeline, including EEG.</p></div>'; return; }
    const pid = st.pipeline.id, mid = st.module.id;
    $('atlas-tree').innerHTML = teams.map(t => {
      const athletes = t.athletes.filter(a => match(t.name) || match(a.name) || a.shelves.some(s => match(s.label)));
      if (q && !athletes.length && !match(t.name)) return '';
      return `<details class="folder team-folder" open><summary ${dragAttr({kind: 'team', id: t.id, pipeline_id: pid, module_id: mid})}><span>▱ ${esc(t.name)} <small class="small-count">${t.athletes.length} athlete(s)</small></span>
        <span class="team-actions"><button type="button" class="secondary-button small-btn" data-select='${esc(JSON.stringify({kind: 'team', id: t.id}))}'>Select team</button><button type="button" class="secondary-button small-btn" data-add-athlete="${esc(t.id)}">+ Athlete</button>${delShelvesBtn({team_id: t.id, pipeline_id: pid}, `all shelves of team ${t.name} in ${pid}`, t.athletes.reduce((n, a) => n + a.shelves.length, 0))}<button type="button" class="danger-button small-btn" data-del-team="${esc(t.id)}" data-name="${esc(t.name)}" data-athletes="${t.athletes.length}" title="Delete the team with its athletes, files and reports in every pipeline">Delete team</button></span></summary>
        <div class="folder-inner">${athletes.map(a => athleteHTML(a, pid, mid)).join('') || '<p class="helper">No athletes yet.</p>'}</div></details>`;
    }).join('');
  }
  // Parts of the pipeline that take data (built or fixture-only); reference and planned parts have no shelves.
  const parts = () => st.pipeline.modules.filter(x => RUNNABLE.includes(x.status) && x.id !== 'ai_analysis');
  const modById = id => st.pipeline.modules.find(x => x.id === id);
  function acceptsHTML(m, compact) {
    const items = m.inputs || [];
    if (!items.length) return '';
    const sup = items.filter(i => i.status === 'supported'), planned = items.filter(i => i.status !== 'supported');
    const tpl = i => i.template_url ? ` <a class="atlas-template" href="${esc(i.template_url)}" download title="Download a CSV template with the expected columns">template</a>` : '';
    if (compact) return `<div class="atlas-accepts"><span class="atlas-accepts-label">Upload:</span>${sup.map(i => `<span class="atlas-accept" title="${esc(i.columns)}">${esc(i.label)} <small>${esc(i.formats)}</small>${tpl(i)}</span>`).join('')}${planned.map(i => `<span class="atlas-accept atlas-accept-planned" title="${esc(i.columns)}">${esc(i.label)} <small>planned</small></span>`).join('')}</div>`;
    return `<table class="atlas-input-table"><thead><tr><th>Data type</th><th>Format</th><th>Expected content</th><th></th></tr></thead><tbody>${items.map(i => `<tr class="${i.status === 'supported' ? '' : 'atlas-accept-planned'}"><td>${esc(i.label)}</td><td>${esc(i.formats)}</td><td>${esc(i.columns)}</td><td>${i.status === 'supported' ? (i.template_url ? `<a href="${esc(i.template_url)}" download>Template</a>` : '') : 'planned'}</td></tr>`).join('')}</tbody></table>`;
  }
  // "Delete shelves" for a team, an athlete or one part (in this pipeline). Hidden when there is nothing to delete.
  const delShelvesBtn = (scope, what, n) => n ? `<button type="button" class="danger-button small-btn" data-del-shelves='${esc(JSON.stringify({...scope, what, n}))}' title="Delete ${esc(what)} (reports are kept)">Delete shelves</button>` : '';
  function shelfHTML(s) {
    return `<div class="recording" ${dragAttr({kind: 'shelf', id: s.id, pipeline_id: s.pipeline_id, module_id: s.module_id})}>
        <div class="recording-top"><strong><span class="atlas-role${s.role === 'reference' ? ' atlas-role-ref' : ''}" title="${esc(s.role)}">${s.role === 'baseline' ? 'B' : s.role === 'reference' ? 'R' : 'T'}</span> ${esc(s.label)}</strong>${badge(s.status)}</div>
        <small>Protocol ${esc(s.protocol)}${s.measurement_date ? ' · measured ' + esc(s.measurement_date) : ''}${s.provenance ? ' · ' + esc(s.provenance.provider_name) + ' ' + esc(s.provenance.record) : ''}</small>
        ${s.files.length ? `<div class="file-pills">${s.files.map(f => `<span class="file-pill" title="SHA-256 ${esc(f.sha256)}">${esc(f.name)}</span>`).join('')}</div>` : ''}
        ${s.missing.length ? `<small class="warning-text">Missing: ${esc(s.missing.join('; '))}</small>` : ''}
        <div class="actions">${modById(s.module_id)?.adapter?.entry_form && !modById(s.module_id)?.adapter?.entry_keeps_upload ? '' : `<button type="button" class="secondary-button small-btn" data-import="${esc(s.id)}">+ Upload data</button>`}<button type="button" class="secondary-button small-btn" data-select='${esc(JSON.stringify({kind: 'shelf', id: s.id, pipeline_id: s.pipeline_id, module_id: s.module_id}))}'>Select</button><button type="button" class="danger-icon" data-delete-shelf="${esc(s.id)}" aria-label="Delete shelf ${esc(s.label)}" title="Delete shelf (reports are kept)">×</button></div>
      </div>`;
  }
  function partHTML(a, m) {
    const shelves = a.shelves.filter(s => s.module_id === m.id);
    const group = role => shelves.filter(s => s.role === role).map(shelfHTML).join('') || '<p class="helper">None yet.</p>';
    const current = m.id === st.module.id;
    const ref = !!(m.adapter && m.adapter.reference_footage);
    const tag = m.status === 'fixture' ? '<span class="atlas-part-tag atlas-fixture">synthetic fixtures only</span>' : '<span class="atlas-part-tag atlas-implemented">real data</span>';
    return `<details class="folder part-folder${current ? ' part-current' : ''}" data-part="${esc(m.id)}" ${current || shelves.length ? 'open' : ''}>
      <summary ${dragAttr({kind: 'athlete', id: a.id, pipeline_id: st.pipeline.id, module_id: m.id})}><span>◇ ${esc(m.name)} ${tag} <small class="small-count">${shelves.length} shelf(s)</small></span>
        <span class="athlete-actions">${current ? '<span class="atlas-part-processing">processing this part</span>' : `<button type="button" class="secondary-button small-btn" data-process-part="${esc(m.id)}">Process this part</button>`}${delShelvesBtn({athlete_id: a.id, pipeline_id: st.pipeline.id, module_id: m.id}, `all ${m.name} shelves of ${a.name}`, shelves.length)}</span></summary>
      <div class="folder-inner">${m.adapter && m.adapter.entry_form && !m.adapter.entry_keeps_upload ? '' : acceptsHTML(m, true)}
        <div class="group-heading">BASELINE</div>${group('baseline')}<div class="group-heading">TESTING</div>${group('testing')}
        ${ref ? `<div class="group-heading" title="Footage of a runner whose form you consider a model. Every video of this part is compared with all reference clips in the workspace.">REFERENCE FOOTAGE (model form)</div>${group('reference')}` : ''}
        ${m.adapter && m.adapter.entry_form ? `<div class="actions atlas-entry-actions">${['baseline', 'testing'].map(role => `<button type="button" class="primary-button small-btn" data-enter="${esc(a.id)}" data-module="${esc(m.id)}" data-role="${role}">${entryButton(m.adapter.entry_form, role)}</button>`).join('')}</div><p class="helper">${m.adapter.entry_form === 'checkin' ? 'At least 2 answered baseline check-ins, then 1 testing check-in; an answered testing check-in is compared automatically.' : 'At least 2 baseline sessions, then 1 testing session; saving the testing session starts the analysis and comparison.'} ${ENTRY_HINT[m.adapter.entry_form] || ''}</p>${m.adapter.entry_form === 'checkin' ? checkinWindow(a) : ''}${m.adapter.entry_keeps_upload ? `<div class="actions"><button type="button" class="secondary-button small-btn" data-add-shelf="${esc(a.id)}" data-module="${esc(m.id)}" data-role="baseline">+ Baseline shelf (CSV)</button><button type="button" class="secondary-button small-btn" data-add-shelf="${esc(a.id)}" data-module="${esc(m.id)}" data-role="testing">+ Testing shelf (CSV)</button></div>` : ''}` : `
        <div class="actions"><button type="button" class="secondary-button small-btn" data-add-shelf="${esc(a.id)}" data-module="${esc(m.id)}" data-role="baseline">+ Baseline shelf</button><button type="button" class="secondary-button small-btn" data-add-shelf="${esc(a.id)}" data-module="${esc(m.id)}" data-role="testing">+ Testing shelf</button>${ref ? `<button type="button" class="secondary-button small-btn" data-add-shelf="${esc(a.id)}" data-module="${esc(m.id)}" data-role="reference">+ Reference shelf</button>` : ''}</div>`}</div></details>`;
  }
  function athleteHTML(a, pid, mid) {
    const n = a.shelves.length;
    return `<details class="folder athlete-folder" open><summary ${dragAttr({kind: 'athlete', id: a.id, pipeline_id: pid, module_id: mid})}><span>♙ ${esc(a.name)} <small class="small-count">${n} shelf(s) in ${esc(pid)}</small></span>
      <span class="athlete-actions"><button type="button" class="secondary-button small-btn" data-select='${esc(JSON.stringify({kind: 'athlete', id: a.id}))}'>Select athlete</button>${delShelvesBtn({athlete_id: a.id, pipeline_id: pid}, `all shelves of ${a.name} in ${pid}`, n)}</span></summary>
      <div class="folder-inner">${parts().map(m => partHTML(a, m)).join('')}</div></details>`;
  }
  function protocolFor(mid) {
    if (mid === st.module.id) return params().protocol;
    const saved = (st.last.settings || {})[`${st.pipeline.id}/${mid}/protocol`];
    if (saved) return saved;
    if (mid === 'hrv') return st.last.protocol || 'resting';
    return (modById(mid)?.adapter?.settings || []).find(f => f.id === 'protocol')?.default;
  }
  function askName(title) {
    return new Promise(resolve => {
      const dlg = $('atlas-name-dialog'), input = $('atlas-name-value');
      $('atlas-name-title').textContent = title; input.value = '';
      const done = v => { dlg.close(); $('atlas-name-form').onsubmit = null; $('atlas-name-cancel').onclick = null; resolve(v); };
      $('atlas-name-form').onsubmit = e => { e.preventDefault(); done(input.value.trim() || null); };
      $('atlas-name-cancel').onclick = () => done(null);
      dlg.showModal(); input.focus();
    });
  }
  $('atlas-search').addEventListener('input', renderTree);
  $('atlas-add-team').addEventListener('click', () => safe(async () => {
    const name = await askName('Create Team'); if (!name) return;
    await post('/v3/teams', {name}); await loadDirectory();
  }));
  $('atlas-tree').addEventListener('click', e => {
    const b = e.target.closest('button'); if (!b) return;
    if (b.closest('summary')) e.preventDefault();
    if (b.dataset.addAthlete) safe(async () => { const name = await askName('Create Athlete'); if (!name) return; await post('/v3/athletes', {team_id: b.dataset.addAthlete, name}); await loadDirectory(); });
    if (b.dataset.addShelf) safe(async () => { const mid = b.dataset.module || st.module.id; await post('/v3/shelves', {athlete_id: b.dataset.addShelf, pipeline_id: st.pipeline.id, module_id: mid, role: b.dataset.role, protocol: protocolFor(mid)}); await loadDirectory(); });
    if (b.dataset.ciCopy) safe(async () => { await navigator.clipboard.writeText(b.dataset.ciCopy); notify('Check-in link copied. Send it to the athlete yourself (it works once).', 'success'); });
    if (b.dataset.ciResend) safe(async () => { const r = await post(`/v3/checkins/${b.dataset.ciResend}/resend`, {}); notify(r.delivery.sent ? `Sent again to ${r.email}.` : (r.delivery.error ? `Not sent: ${r.delivery.error}` : 'Dev mode: nothing is emailed. Copy the link instead.'), r.delivery.sent ? 'success' : 'normal'); await loadDirectory(); });
    if (b.dataset.ciCancel) safe(async () => { if (!confirm('Cancel this check-in? The link stops working.')) return; await api('/v3/checkins/' + b.dataset.ciCancel, {method: 'DELETE'}); await loadDirectory(); });
    if (b.dataset.ciView) safe(() => viewCheckin(b.dataset.ciView));
    if (b.dataset.ciRefresh) safe(loadDirectory);
    if (b.dataset.enter) openEntry(b.dataset.enter, b.dataset.module, b.dataset.role);
    if (b.dataset.processPart) location.hash = `#pipeline/${st.pipeline.id}/${b.dataset.processPart}`;
    if (b.dataset.select) { const o = JSON.parse(b.dataset.select); safe(() => chooseTarget({pipeline_id: st.pipeline.id, module_id: st.module.id, ...o})); }
    if (b.dataset.import) openImport(b.dataset.import);
    if (b.dataset.delShelves) safe(async () => {
      const {what, n, ...scope} = JSON.parse(b.dataset.delShelves);
      if (!confirm(`Delete ${what}?\n\nThis deletes ${n} shelf(s) and their uploaded files and entries. Reports already made from them are kept. This cannot be undone.`)) return;
      const r = await post('/v3/shelves/delete', scope);
      notify(`Deleted ${r.shelves} shelf(s). Reports were kept.`, 'success'); await loadDirectory();
    });
    if (b.dataset.delTeam) safe(async () => {
      if (!confirm(`Delete team "${b.dataset.name}"?\n\nThis permanently deletes its ${b.dataset.athletes} athlete(s), all their uploaded files in every pipeline (EEG included) and every report. This cannot be undone.`)) return;
      await api('/v3/teams/' + b.dataset.delTeam, {method: 'DELETE'});
      notify(`Team "${b.dataset.name}" deleted.`, 'success'); await loadDirectory();
    });
    if (b.dataset.deleteShelf) safe(async () => { if (!confirm('Delete this shelf and its files? Reports made from it are kept.')) return; await api('/v3/shelves/' + b.dataset.deleteShelf, {method: 'DELETE'}); await loadDirectory(); });
  });
  // ------------------------------------------------------------------ P04 entry form (strength, sprint, endurance)
  // Writes the session as a JSON entry file on a new shelf (one session per shelf), plus an optional video.
  const today = () => new Date().toISOString().slice(0, 10);
  const opt = (v, label, sel) => `<option value="${esc(v)}"${v === sel ? ' selected' : ''}>${esc(label)}</option>`;
  const fld = (id, label, attrs = '', help = '') => `<label class="field">${esc(label)}<input id="ent-${id}" ${attrs}>${help ? `<small class="secondary-text">${esc(help)}</small>` : ''}</label>`;
  const splitRow = (d = '', t = '') => `<div class="atlas-entry-row" data-row><span>Split</span><input type="number" step="0.5" min="1" placeholder="distance m" aria-label="Split distance (m)" value="${esc(d)}" data-k="distance_m"><input type="number" step="0.01" min="0.1" placeholder="time s" aria-label="Split time (s)" value="${esc(t)}" data-k="time_s"></div>`;
  const VIDEO_ACCEPT = '.mp4,.mov,.avi,.m4v,.webm';
  const ENTRY_HINT = {strength: 'Pick the exercise and type the weight.', sprint: 'Type the distance and time and add the video of the athlete running.',
    endurance: 'Type the distance and time and add the video of the athlete running.', sleep: 'Type bedtime, wake time and, if known, hours asleep.',
    wellness: 'Five 1-5 ratings each morning.', soreness: 'Overall muscle soreness 0-10, legs and upper body if useful.',
    perceived_recovery: 'One 0-10 rating of how recovered the athlete feels.',
    recovery_blood: 'Upload the lab report PDF. Atlas reads CK, CRP, urea, cortisol and testosterone itself; anything it cannot read for sure is left out and listed in the report.',
    lab_pdf: 'Upload the lab report PDF. Atlas reads the results itself; anything it cannot read for sure is left out and listed in the report.', morning_hr: 'Upload the morning recording from the chest strap or HRV app (RR intervals) or a raw ECG. Atlas computes resting heart rate, RMSSD and ln RMSSD itself.'};
  ENTRY_HINT.intake = 'Type body weight (and body fat % with its method) and every food eaten that day with its grams; Atlas computes the nutrients.';
  ENTRY_HINT.checkin = 'Type the athlete\'s email and press Send: they get a private link to a questionnaire on mood, motivation, stress, mindset and workload. Their answers appear below and are filed automatically.';
  ENTRY_HINT.injury_eeg = 'Upload a resting EEG file (EDF, BDF or FIF). Atlas compares it with the athlete\'s own baseline recordings.';
  ENTRY_HINT.injury_screen = 'Type the screening tests done that day (Nordic, hip strength, hop, Y-balance, reaction time).';
  ENTRY_HINT.event = 'Pick the sport (running, swimming, cycling or lifting; one athlete can have baselines in several sports), name the event, type the time or the weight lifted, and add a side-view video if you have one.';
  ENTRY_HINT.conditions = 'Pick the place, press "Source today\'s weather" (or type it for another day) and add the flight if the athlete travelled. Heat, humidity and jet lag go into the report.';
  const entryButton = (part, role) => part === 'event' ? `+ Enter ${role} performance` : part === 'intake' || part === 'conditions' ? `+ Enter ${role} day` : part === 'checkin' ? `+ Send ${role} check-in` : FILE_ONLY[part] ? `+ Upload ${role} ${FILE_ONLY[part].noun}` : `+ Enter ${role} session`;

  // ---- P06 emailed check-in (owner 2026-12-05 23:31Z): send a link, answers come back into the response window
  const CI_STATUS = {sent: 'Waiting for answers', filing: 'Saving answers', answered: 'Answered', expired: 'Expired', cancelled: 'Cancelled'};
  const ciWhen = iso => iso ? iso.slice(0, 16).replace('T', ' ') : '';
  function checkinWindow(a) {
    const all = st.checkins?.checkins || [], mine = all.filter(c => c.athlete_id === a.id);
    const mail = st.checkins?.mail;
    const row = c => `<li class="atlas-ci-row atlas-ci-${esc(c.status)}">
        <div><span class="atlas-role" title="${esc(c.role)}">${c.role === 'baseline' ? 'B' : 'T'}</span> <strong>${esc(c.email)}</strong> <span class="atlas-ci-status">${esc(CI_STATUS[c.status] || c.status)}</span></div>
        <small>Sent ${esc(ciWhen(c.created_at))} UTC${c.status === 'sent' ? ` · link valid until ${esc(ciWhen(c.expires_at))}` : ''}${c.answered_at ? ` · answered ${esc(ciWhen(c.answered_at))}` : ''}${c.delivery?.mode === 'dev' ? ' · not emailed (dev mode)' : c.delivery?.sent ? ' · emailed' : c.delivery?.error ? ` · <span class="warning-text">email failed: ${esc(c.delivery.error)}</span>` : ''}${c.note ? ' · ' + esc(c.note) : ''}</small>
        <div class="actions">${c.status === 'sent' ? `<button type="button" class="secondary-button small-btn" data-ci-copy="${esc(c.link)}">Copy link</button><button type="button" class="secondary-button small-btn" data-ci-resend="${esc(c.id)}">${mail?.mode === 'smtp' ? 'Resend email' : 'Retry email'}</button><button type="button" class="secondary-button small-btn" data-ci-cancel="${esc(c.id)}">Cancel</button>` : ''}${c.status === 'answered' ? `<button type="button" class="primary-button small-btn" data-ci-view="${esc(c.id)}">View answers</button>` : ''}</div></li>`;
    return `<div class="atlas-ci-window"><div class="group-heading">RESPONSES <button type="button" class="secondary-button small-btn" data-ci-refresh="1">Refresh</button></div>
      ${mail && mail.mode !== 'smtp' ? '<p class="helper warning-text">Dev mode: no email provider is set up, so Atlas does not email the athlete. Use "Copy link" and send it yourself.</p>' : ''}
      ${mine.length ? `<ul class="atlas-ci-list">${mine.map(row).join('')}</ul>` : '<p class="helper">No check-ins sent to this athlete yet.</p>'}</div>`;
  }
  // Owner (2026-12-06): an athlete's answers appear in the open pipeline on their own, no refresh. While any check-in
  // is waiting, the list is checked every 4 s (paused while the tab is hidden); a change reloads the directory.
  const ciKey = list => (list || []).map(c => c.id + ':' + c.status).sort().join('|');
  function watchCheckins() {
    clearTimeout(st.ciTimer);
    const waiting = (st.checkins?.checkins || []).some(c => c.status === 'sent' || c.status === 'filing');
    if (!waiting || st.pipeline?.id !== 'P06') return;
    st.ciTimer = setTimeout(() => safe(async () => {
      if (document.hidden || st.pipeline?.id !== 'P06') return watchCheckins();
      const now = await api('/v3/checkins?module_id=checkin').catch(() => null);
      if (!now || ciKey(now.checkins) === ciKey(st.checkins?.checkins)) { if (now) st.checkins = now; return watchCheckins(); }
      const before = Object.fromEntries((st.checkins?.checkins || []).map(c => [c.id, c.status]));
      const fresh = now.checkins.filter(c => c.status === 'answered' && before[c.id] && before[c.id] !== 'answered');
      await loadDirectory();      // shelves, Responses and the waiting list; calls watchCheckins again
      for (const c of fresh) {
        const label = `Check-in from ${c.email} (${c.role})`;
        if (c.job_id) { notify(`${label} answered. Comparing it with the baselines…`, 'success'); pollJob(c.job_id, label); }
        else notify(`${label} answered and saved as a ${c.role} session.${c.note ? ' ' + c.note : ''}`, 'success');
      }
    }), 4000);
  }
  document.addEventListener('visibilitychange', () => { if (!document.hidden && st.pipeline?.id === 'P06') safe(loadDirectory); });
  async function sendCheckin(athleteId, role) {
    const status = $('atlas-entry-status'), email = (val('email') || '').trim();
    if (!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email)) { status.textContent = 'Type the athlete\'s email address.'; status.className = 'import-status error'; return; }
    $('atlas-entry-save').disabled = true; status.textContent = 'Sending…'; status.className = 'import-status';
    try {
      const r = await post('/v3/checkins', {athlete_id: athleteId, role, email, days_valid: +(val('days') || 7)});
      remember({checkin_email: {...(st.last.checkin_email || {}), [athleteId]: email}});
      $('atlas-entry-dialog').close();
      if (r.delivery.sent) notify(`Check-in sent to ${email} (${role}). The answers will appear under Responses.`, 'success');
      else if (r.delivery.mode === 'dev') notify(`Dev mode: nothing was emailed. Copy the link under Responses and send it to ${email} yourself.`, 'normal');
      else notify(`The check-in was created but the email failed: ${r.delivery.error}. Use "Copy link" or "Resend email".`, 'error');
    } catch (e) { status.textContent = e.message; status.className = 'import-status error'; $('atlas-entry-save').disabled = false; }
    await loadDirectory();
  }
  async function viewCheckin(id) {
    const r = await api(`/v3/checkins/${id}/response`), q = r.questionnaire, e = r.entry, ans = e.answers;
    const sec = s => `<h3>${esc(s.title)}</h3><table class="atlas-input-table"><tbody>${s.items.map(([i, label]) => `<tr><td>${esc(label)}</td><td>${ans[i]} · ${esc(s.scale[ans[i]])}</td></tr>`).join('')}</tbody></table>`;
    $('atlas-entry-context').textContent = `P06 · CHECK-IN · ${r.request.role.toUpperCase()}${e.synthetic ? ' · SYNTHETIC' : ''}`;
    $('atlas-entry-title').textContent = `Answers from ${r.request.email}, ${e.date}`;
    $('atlas-entry-body').innerHTML = `<div class="atlas-ci-answers">
      <p class="helper">The athlete does not see any score. Scores and the comparison with this athlete's baseline are in the report once 2 baselines and a testing check-in are answered. Not a diagnosis.</p>
      <h3>In the athlete's own words</h3>${q.open.map(o => `<div class="atlas-ci-open"><strong>${esc(o.question)}</strong><p>${e.open[o.id] ? esc(e.open[o.id]).replaceAll('\n', '<br>') : '<em>(left blank)</em>'}</p></div>`).join('')}
      <p class="helper">If anything the athlete wrote worries you about their safety, follow your club's or organisation's safeguarding procedure.</p>
      <h3>Motivation, mindset and workload (0-10, Atlas items, not a validated scale)</h3><table class="atlas-input-table"><tbody>${q.atlas_items.map(i => `<tr><td>${esc(i.question)}</td><td>${ans[i.id]} <small>(0 ${esc(i.lo)} - 10 ${esc(i.hi)})</small></td></tr>`).join('')}</tbody></table>
      ${q.sections.map(sec).join('')}</div>`;
    $('atlas-entry-status').textContent = '';
    $('atlas-entry-save').hidden = true; $('atlas-entry-cancel').textContent = 'Close';
    const dlg = $('atlas-entry-dialog'), close = () => { dlg.close(); $('atlas-entry-save').hidden = false; $('atlas-entry-cancel').textContent = 'Cancel'; };
    $('atlas-entry-close').onclick = close; $('atlas-entry-cancel').onclick = close; $('atlas-entry-form').onsubmit = ev => ev.preventDefault();
    dlg.showModal();
  }
  const more = (inner) => `<details class="atlas-entry-more"><summary>More details (optional)</summary>${inner}</details>`;
  const rate = (id, label, anchors) => `<label class="field">${esc(label)} <small class="secondary-text">${esc(anchors)}</small><select id="ent-${id}" required><option value="">–</option>${[1, 2, 3, 4, 5].map(n => `<option value="${n}">${n}</option>`).join('')}</select></label>`;
  const rate10 = (id, label, anchors, req = true) => `<label class="field">${esc(label)} <small class="secondary-text">${esc(anchors)}</small><select id="ent-${id}"${req ? ' required' : ''}><option value="">–</option>${[0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10].map(n => `<option value="${n}">${n}</option>`).join('')}</select></label>`;
  // ---- P07 food rows: search USDA FoodData Central on the server, pick a food, type grams
  const foodRow = () => `<div class="atlas-food-row" data-food-row><div class="atlas-food-pick"><input type="search" data-k="name" placeholder="Search a food, e.g. oats" aria-label="Food" autocomplete="off"><ul class="atlas-food-list" hidden></ul></div><input type="number" data-k="grams" step="1" min="0.1" max="5000" placeholder="grams" aria-label="Grams"><small data-k="est" class="secondary-text"></small><button type="button" class="danger-icon" data-food-del aria-label="Remove food">×</button></div>`;
  function foodTotal() {
    const t = {kcal: 0, carb: 0, prot: 0, fat: 0};
    document.querySelectorAll('#ent-foods [data-food-row]').forEach(r => {
      const p = r.dataset.per ? JSON.parse(r.dataset.per) : null, g = +r.querySelector('[data-k=grams]').value || 0;
      const est = r.querySelector('[data-k=est]');
      if (!p || !g) { est.textContent = ''; return; }
      const f = k => (p[k] || 0) * g / 100;
      t.kcal += f('energy_kcal'); t.carb += f('carb_g'); t.prot += f('protein_g'); t.fat += f('fat_g');
      est.textContent = `${Math.round(f('energy_kcal'))} kcal`;
    });
    const el = $('ent-food-total');
    if (el) el.textContent = t.kcal ? `So far: ${Math.round(t.kcal)} kcal · carbohydrate ${Math.round(t.carb)} g · protein ${Math.round(t.prot)} g · fat ${Math.round(t.fat)} g (Atlas recomputes everything, including vitamins and minerals, when you save).` : '';
    return t;
  }
  function wireFoods() {
    const box = $('ent-foods'); if (!box) return;
    const add = () => { box.insertAdjacentHTML('beforeend', foodRow()); };
    for (let i = 0; i < 3; i++) add();
    $('ent-add-food').onclick = () => { add(); box.lastElementChild.querySelector('[data-k=name]').focus(); };
    let timer = null, seq = 0;
    box.addEventListener('input', e => {
      const r = e.target.closest('[data-food-row]'); if (!r) return;
      if (e.target.dataset.k === 'grams') return foodTotal();
      delete r.dataset.fdc; delete r.dataset.per; foodTotal();
      const q = e.target.value.trim(), list = r.querySelector('.atlas-food-list');
      clearTimeout(timer);
      if (q.length < 2) { list.hidden = true; return; }
      const mine = ++seq;
      timer = setTimeout(() => safe(async () => {
        const res = await api('/v3/foods?limit=20&q=' + encodeURIComponent(q));
        if (mine !== seq) return;
        list.innerHTML = res.foods.length ? res.foods.map(f => `<li><button type="button" data-pick='${esc(JSON.stringify({id: f.fdc_id, name: f.name, per: f.per_100g}))}'>${esc(f.name)} <small>${f.per_100g.energy_kcal ?? '?'} kcal/100 g</small></button></li>`).join('')
          : `<li class="helper">No food matches "${esc(q)}". Try fewer or different words.${res.table.table === 'subset' ? ' The full food table is still loading on the server; only 71 common foods are available for now.' : ''}</li>`;
        list.hidden = false;
      }), 200);
    });
    box.addEventListener('keydown', e => {   // Enter picks the first match instead of saving the day
      if (e.key !== 'Enter' || !e.target.closest('[data-food-row]')) return;
      e.preventDefault();
      if (e.target.dataset.k === 'name') e.target.closest('[data-food-row]').querySelector('[data-pick]')?.click();
    });
    box.addEventListener('click', e => {
      const del = e.target.closest('[data-food-del]'); if (del) { del.closest('[data-food-row]').remove(); foodTotal(); return; }
      const b = e.target.closest('[data-pick]'); if (!b) return;
      const f = JSON.parse(b.dataset.pick), r = b.closest('[data-food-row]');
      r.dataset.fdc = f.id; r.dataset.per = JSON.stringify(f.per);
      r.querySelector('[data-k=name]').value = f.name; b.closest('.atlas-food-list').hidden = true;
      r.querySelector('[data-k=grams]').focus(); foodTotal();
    });
  }
  // ---- P08 place picker (GeoNames on the server), today's weather (MET Norway) and the optional flight
  const placePick = (id, label, ph) => `<label class="field">${esc(label)}<div class="atlas-food-pick" data-place="${id}"><input type="search" id="ent-${id}" placeholder="${esc(ph)}" autocomplete="off"><ul class="atlas-food-list" hidden></ul></div></label>`;
  function wirePlaces() {
    let timer = null, seq = 0;
    document.querySelectorAll('[data-place]').forEach(box => {
      const inp = box.querySelector('input'), list = box.querySelector('ul');
      inp.addEventListener('input', () => {
        delete box.dataset.pid; delete box.dataset.label; clearTimeout(timer);
        const q = inp.value.trim(); if (q.length < 2) { list.hidden = true; return; }
        const mine = ++seq;
        timer = setTimeout(() => safe(async () => {
          const res = await api('/v3/places?limit=12&q=' + encodeURIComponent(q)); if (mine !== seq) return;
          list.innerHTML = res.places.length ? res.places.map(p => `<li><button type="button" data-pid="${esc(p.geonameid)}" data-label="${esc(p.label)}">${esc(p.label)} <small>${esc(p.timezone)}${p.elevation_m != null ? ' · ' + p.elevation_m + ' m' : ''}</small></button></li>`).join('')
            : `<li class="helper">No city matches "${esc(q)}" (cities with 15,000+ people).${res.table.table === 'subset' ? ' The full place list is still loading on the server.' : ''}</li>`;
          list.hidden = false;
        }), 200);
      });
      inp.addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); list.querySelector('[data-pid]')?.click(); } });
      list.addEventListener('click', e => {
        const b = e.target.closest('[data-pid]'); if (!b) return;
        box.dataset.pid = b.dataset.pid; box.dataset.label = b.dataset.label; inp.value = b.dataset.label; list.hidden = true;
      });
    });
    const last = (st.last.p08_place || {})[st.entryAthlete];
    if (last) { const b = document.querySelector('[data-place="place"]'); b.dataset.pid = last.id; b.dataset.label = last.label; $('ent-place').value = last.label; }
    $('ent-getwx').onclick = () => safe(async () => {
      const b = document.querySelector('[data-place="place"]'), out = $('ent-wx-status');
      if (!b.dataset.pid) { out.textContent = 'Pick the place from the list first.'; out.className = 'helper error'; return; }
      out.textContent = 'Getting the forecast…'; out.className = 'helper';
      try {
        const w = await api('/v3/weather/now?place_id=' + encodeURIComponent(b.dataset.pid));
        $('ent-temp').value = w.temp_c ?? ''; $('ent-rh').value = w.rh_pct ?? ''; $('ent-wind').value = w.wind_ms ?? '';
        $('ent-rain').value = w.precip_mm ?? ''; $('ent-cloud').value = w.cloud_pct ?? ''; $('ent-date').value = w.local_date;
        st.wx = w;
        out.textContent = `${w.place}: ${w.temp_c} °C, humidity ${w.rh_pct} %, wind ${w.wind_ms} m/s (forecast for ${w.forecast_time.replace('T', ' ').slice(0, 16)} UTC; today ${w.today_min_c} to ${w.today_max_c} °C). ${w.credit}.`;
      } catch (e) { out.textContent = e.message; out.className = 'helper error'; }
    });
    ['temp', 'rh', 'wind', 'rain', 'cloud'].forEach(k => $('ent-' + k).addEventListener('input', () => { st.wx = null; }));
    $('ent-add-flight').onclick = () => { $('ent-flight').hidden = false; $('ent-add-flight').hidden = true; };
    $('ent-del-flight').onclick = () => { $('ent-flight').hidden = true; $('ent-add-flight').hidden = false; };
  }
  function entryForm(part, m) {
    const o = m.adapter.entry_options || {};
    if (part === 'conditions') return `<div class="group-heading">WEATHER WHERE THE ATHLETE TRAINS</div><div class="atlas-entry-grid">
        ${placePick('place', 'Place', 'Search a city, e.g. Denver')}
        ${fld('date', 'Date', `type="date" value="${today()}" required`)}
        <label class="field">Setting<select id="ent-setting">${(o.settings || []).map(x => opt(x, x[0].toUpperCase() + x.slice(1), 'outdoor')).join('')}</select></label></div>
      <div class="actions"><button type="button" class="secondary-button small-btn" id="ent-getwx">Source today's weather</button></div>
      <p class="helper" id="ent-wx-status">Sources the MET Norway forecast for this hour at the place, or type the values for another day.</p>
      <div class="atlas-entry-grid">
        ${fld('temp', 'Air temperature (°C)', 'type="number" step="0.1" min="-50" max="60"')}
        ${fld('rh', 'Relative humidity (%)', 'type="number" step="1" min="0" max="100"')}
        ${fld('wind', 'Wind (m/s, optional)', 'type="number" step="0.1" min="0" max="80"')}
        ${fld('rain', 'Rain in the hour (mm, optional)', 'type="number" step="0.1" min="0" max="300"')}
        ${fld('cloud', 'Cloud cover (%, optional)', 'type="number" step="1" min="0" max="100"')}</div>
      <div class="group-heading">TRAVEL</div>
      <div class="actions"><button type="button" class="secondary-button small-btn" id="ent-add-flight">+ Add a flight</button></div>
      <div id="ent-flight" hidden><div class="atlas-entry-grid">
        ${placePick('from', 'From (start city)', 'e.g. New York')}
        ${fld('dep', 'Departure (local time there)', 'type="datetime-local"')}
        ${placePick('to', 'To (end city)', 'e.g. London')}
        ${fld('arr', 'Arrival (local time there)', 'type="datetime-local"')}</div>
        <button type="button" class="secondary-button small-btn" id="ent-del-flight">Remove the flight</button></div>
      <div class="atlas-entry-grid">${fld('jl', 'Jet lag rating, athlete (0 none - 10 severe, optional)', 'type="number" step="1" min="0" max="10"')}</div>
      <p class="helper">Atlas keeps temperature, humidity, the heat index and an estimated WBGT for the report, and from the flight works out the time zones crossed and how far the athlete is likely to be through adjusting (about 1 day per time zone, longer eastward). Weather is a forecast for the city, not a reading at the venue. Not a diagnosis.</p>`;
    if (part === 'intake') return `<div class="atlas-entry-grid">
        ${fld('date', 'Date', `type="date" value="${today()}" required`)}
        <label class="field">Kind of day<select id="ent-daytype">${(o.day_types || []).map(x => opt(x, x[0].toUpperCase() + x.slice(1) + ' day', 'training')).join('')}</select></label>
        ${fld('bm', 'Body weight (kg)', 'type="number" step="0.1" min="25" max="250" required', 'Morning, after the toilet, before eating.')}
        ${fld('bf', 'Body fat % (optional)', 'type="number" step="0.1" min="2" max="60"')}
        <label class="field">Body fat measured by<select id="ent-bfm"><option value="">–</option>${(o.bf_methods || []).map(x => opt(x.id, x.label, (st.last.p07_bfm || {})[st.entryAthlete] || '')).join('')}</select></label>
        <label class="field">Sex (for reference intakes, optional)<select id="ent-sex"><option value="">–</option>${opt('female', 'Female', (st.last.p07_sex || {})[st.entryAthlete] || '')}${opt('male', 'Male', (st.last.p07_sex || {})[st.entryAthlete] || '')}</select></label></div>
      <div class="group-heading">FOODS EATEN THIS DAY</div>
      <div id="ent-foods" class="atlas-food-rows"></div>
      <div class="actions"><button type="button" class="secondary-button small-btn" id="ent-add-food">+ Add food</button></div>
      <p class="helper" id="ent-food-total"></p>
      <p class="helper">Type part of a food name (for example "rice cooked", "chicken breast roasted", "banana") and pick it from the list, then type the grams eaten. Atlas looks every food up in USDA FoodData Central and computes energy, carbohydrate, protein, fat, fibre, vitamins and minerals. Include drinks, oils and sauces. Body fat % from different methods is not compared. Not a diagnosis.</p>`;
    if (part === 'checkin') return `<div class="atlas-entry-grid">
        ${fld('email', 'Athlete\'s email', `type="email" required autocomplete="off" placeholder="name@example.com" value="${esc((st.last.checkin_email || {})[st.entryAthlete] || '')}"`)}
        <label class="field">Link valid for<select id="ent-days">${[3, 7, 14].map(d => opt(String(d), `${d} days`, '7')).join('')}</select></label></div>
      <p class="helper">The athlete gets a private link (it works once) to ${o.questions || 47} rating questions and ${o.open_questions || 5} written questions: mood right now (Brunel Mood Scale, BRUMS), stress over the past week (DASS-21 stress items), well-being over two weeks (WHO-5), motivation, mindset and workload (Atlas items, not a validated scale), and open questions on how they are managing the workload. About 8 minutes. The athlete never sees a score.</p>
      ${st.checkins?.mail?.mode === 'smtp' ? '' : '<p class="helper warning-text">Dev mode: no email provider is set up yet, so nothing is emailed. After you press Send, copy the link under Responses and send it to the athlete yourself.</p>'}`;
    if (part === 'event') return `<div class="atlas-entry-grid">
        <label class="field">Sport / activity (also picks the video analysis)<select id="ent-sport">${(o.sports || []).map(x => opt(x.id, x.label, (st.last.p11_sport || {})[st.entryAthlete] || 'running')).join('')}</select></label>
        ${fld('event', 'Event', `type="text" maxlength="60" required placeholder="e.g. 5000 m, 100 m freestyle, back squat" value="${esc((st.last.p11_event || {})[st.entryAthlete] || '')}"`)}
        ${fld('date', 'Date', `type="date" value="${today()}" required`)}</div>
      <div class="atlas-entry-grid" id="ent-timed">
        ${fld('dist', 'Distance (m)', 'type="number" step="any" min="1"')}
        ${fld('time', 'Time (h:mm:ss, mm:ss or seconds)', 'type="text" placeholder="e.g. 17:45.3"')}</div>
      <div class="atlas-entry-grid" id="ent-lift" hidden>
        ${fld('kg', 'Weight lifted (kg)', 'type="number" step="0.5" min="0" max="600"')}
        ${fld('reps', 'Reps (optional)', 'type="number" step="1" min="1" max="50"')}</div>
      <label class="field">Video of the movement (optional)<input id="ent-video" type="file" accept="${VIDEO_ACCEPT}"><small class="secondary-text">Side view, camera still at hip height, whole body in frame (swimming: the arm above the water, at least 3 strokes).</small><small class="secondary-text" id="ent-video-what"></small></label>
      <p class="helper">Only the same sport and event are compared (a 5000 m with 5000 m runs, a back squat with back squats). The movement in the video is compared with the athlete's own baseline videos.</p>`;
    if (part === 'injury_eeg') return `${filePicker(part)}<div class="atlas-entry-grid">${fld('date', 'Recording date', `type="date" value="${today()}"`)}
        <label class="field">Condition<select id="ent-eyes">${opt('eyes_closed', 'Eyes closed, seated', 'eyes_closed')}${opt('eyes_open', 'Eyes open, seated', '')}</select></label></div>
      <p class="helper">2-5 minutes of resting EEG, same device and montage each time. Record baselines before the season. Atlas compares band power and the alpha peak with the athlete's own baselines; no EEG measure predicts injury, so this is a change check, not a risk score.</p>`;
    if (part === 'injury_screen') return `<div class="atlas-entry-grid">${fld('date', 'Date', `type="date" value="${today()}" required`)}
        ${(o.fields || []).map(x => fld(x.id, `${x.label} (${x.unit})`, `type="number" step="any" min="${x.min}" max="${x.max}"`)).join('')}
        ${fld('device', 'Device / set-up (optional)', 'type="text" maxlength="80" placeholder="e.g. NordBord, handheld dynamometer"')}
        ${fld('prev', 'Previous injury (optional)', 'type="text" maxlength="300" placeholder="e.g. right hamstring strain, March 2026"')}</div>
      <p class="helper">Type only the tests done today. Atlas works out the left-right differences, hip adduction : abduction ratio and hop symmetry, and compares each with the athlete's own baselines. Not an injury prediction.</p>`;
    if (part === 'morning_hr') return `${filePicker(part)}<label class="field">Position on waking<select id="ent-position">${(o.positions || []).map(x => opt(x, x, 'supine')).join('')}</select></label>
      <p class="helper">Nothing to type. Upload the RR-interval export (Polar Sensor Logger, Polar Flow, Elite HRV, Kubios, HRV Logger, or one interval per line) or a raw ECG CSV with a "# fs_hz:" line. Record 2-5 min lying still on waking, same strap and position every morning. Atlas skips the first minute, then computes resting heart rate, RMSSD and ln RMSSD; anything it cannot read is listed in the report. App summary screens and PDFs are not read: Atlas computes the values from the recording.</p>`;
    if (FILE_ONLY[part]) return `${filePicker(part)}<p class="helper">Nothing to type: Atlas reads the values, units, the lab's reference ranges and the draw date from the PDF when it is saved. Results it cannot read for sure are left out of the statistics and listed in the report. Use the same lab and the same time of day (morning, fasted) each time. Not a diagnosis.</p>`;
    if (part === 'soreness') return `<div class="atlas-entry-grid">
        ${fld('date', 'Date', `type="date" value="${today()}" required`)}
        ${(o.items || []).map(i => rate10(i.id, i.label + (i.required ? '' : ' (optional)'), '0 not sore at all - 10 severely sore', i.required)).join('')}</div>
      <p class="helper">0-10 perceived soreness scale (Sikorski et al. 2013), higher = more sore. Ask every morning the same way, before training. Sharp or joint pain is an injury question, not soreness.</p>`;
    if (part === 'perceived_recovery') return `<div class="atlas-entry-grid">
        ${fld('date', 'Date', `type="date" value="${today()}" required`)}
        ${rate10('prs', 'How recovered do you feel?', '0 very poorly recovered / extremely tired · 5 adequately recovered · 10 very well recovered / highly energetic')}</div>
      <p class="helper">Perceived Recovery Status scale (Laurent et al. 2011). Ask before the warm-up with the scale in front of the athlete.</p>`;
    if (part === 'sleep') return `<div class="atlas-entry-grid">
        ${fld('date', 'Morning of (date)', `type="date" value="${today()}" required`)}
        ${fld('bed', 'Bedtime', 'type="time" required')}
        ${fld('wake', 'Wake time', 'type="time" required')}
        ${fld('sleep', 'Hours asleep (h:mm, optional)', 'type="text" placeholder="7:30" pattern="[0-9:.]+"', 'From a wearable or the athlete\'s estimate. Needed for sleep efficiency.')}
        ${rate('quality', 'Sleep quality (optional)', '1 poor - 5 excellent').replace(' required', '')}</div>
      ${more(`<div class="atlas-entry-grid">
        ${fld('lat', 'Time to fall asleep (min)', 'type="number" step="1" min="0" max="240"')}
        ${fld('awk', 'Awakenings', 'type="number" step="1" min="0" max="50"')}
        <label class="field">Where slept<select id="ent-setting">${(o.settings || []).map(x => opt(x, x, 'home')).join('')}</select></label></div>`)}
      <p class="helper">Population guidance (7-9 h; efficiency 85 % or more) is shown in the report for context only. Atlas compares each night with this athlete's own nights and does not diagnose sleep problems.</p>`;
    if (part === 'wellness') return `<div class="atlas-entry-grid">
        ${fld('date', 'Date', `type="date" value="${today()}" required`)}
        ${(o.items || []).map(i => rate(i.id, i.label, i.anchors)).join('')}</div>
      <p class="helper">Five 1-5 ratings (McLean et al. 2010), higher = better. Ask every morning the same way, before training.</p>`;
    if (part === 'strength') return `<div class="atlas-entry-grid">
        <label class="field">Exercise<select id="ent-exercise">${(o.exercises || []).map(x => opt(x.id, x.label, st.last.p04_exercise || 'back_squat')).join('')}<option value="other">Other…</option></select></label>
        ${fld('other', 'Other exercise name', 'type="text" maxlength="30" placeholder="e.g. landmine press" disabled')}
        ${fld('weight', 'Weight (kg)', 'type="number" step="0.5" min="0" max="600" required', 'Pull-ups, chin-ups and dips: the added weight.')}
        ${fld('reps', 'Reps (optional)', 'type="number" step="1" min="1" max="100"', 'With reps the report also estimates a 1RM.')}
        ${fld('date', 'Date', `type="date" value="${today()}" required`)}</div>`;
    if (part === 'sprint') return `<div class="atlas-entry-grid">
        ${fld('distance', 'Distance (m)', 'type="number" step="0.5" min="5" max="400" value="30" required')}
        ${fld('time', 'Time (s)', 'type="number" step="0.01" min="0.5" max="60" required')}
        <label class="field">Video of the athlete sprinting<input id="ent-video" type="file" accept="${VIDEO_ACCEPT}" required><small class="secondary-text">Side view, camera still, 60 frames/s or more (120-240 better).</small></label>
        ${fld('date', 'Date', `type="date" value="${today()}" required`)}</div>
      ${more(`<div class="atlas-entry-grid">
        <label class="field">Start<select id="ent-start">${(o.starts || []).map(x => opt(x, x, 'standing')).join('')}</select></label>
        <label class="field">Timing<select id="ent-timing">${(o.timings || []).map(x => opt(x, x, 'gates')).join('')}</select></label>
        <label class="field">Clip shows<select id="ent-phase">${opt('max_velocity', 'maximal-velocity phase', 'max_velocity')}${opt('acceleration', 'acceleration phase', '')}</select></label>
        ${fld('offset', 'Time offset added (s)', 'type="number" step="0.01" min="0" max="1.5" value="0"', 'If the clock starts after the first movement.')}
        ${fld('bm', 'Body mass (kg)', 'type="number" step="0.1" min="30" max="200"')}
        ${fld('height', 'Height (m)', 'type="number" step="0.01" min="1.2" max="2.3"', 'Body mass and height add air resistance to the force values.')}
        ${fld('temp', 'Air temperature (°C)', 'type="number" step="0.5" min="-20" max="50"')}
        ${fld('wind', 'Wind (m/s, head wind negative)', 'type="number" step="0.1" min="-10" max="10" value="0"')}</div>
      <div class="group-heading">SPLIT TIMES (2 or more give the acceleration profile)</div><div id="ent-rows">${splitRow()}${splitRow()}</div>
      <button type="button" class="secondary-button small-btn" id="ent-add-row">+ Add split</button>`)}
      <p class="helper">Running economy (oxygen cost at a steady speed) does not apply to maximal sprints; the report shows speed, step and contact measures from the video instead.</p>`;
    return `<div class="atlas-entry-grid">
        ${fld('km', 'Distance (km)', 'type="number" step="0.01" min="0.1" max="300" required')}
        ${fld('dur', 'Time (h:mm:ss or mm:ss)', 'type="text" placeholder="45:00" required pattern="[0-9:]+"')}
        <label class="field">Video of the athlete running<input id="ent-video" type="file" accept="${VIDEO_ACCEPT}" required><small class="secondary-text">Side view, camera still at hip height; 50 frames/s or more for contact time.</small></label>
        ${fld('date', 'Date', `type="date" value="${today()}" required`)}</div>
      ${more(`<div class="atlas-entry-grid">
        <label class="field">Effort<select id="ent-effort">${(o.efforts || []).map(x => opt(x, x.replace('_', ' '), 'steady')).join('')}</select></label>
        <label class="field">Surface<select id="ent-surface">${(o.surfaces || []).map(x => opt(x, x, 'road')).join('')}</select></label>
        ${fld('vspeed', 'Speed while filmed (km/h)', 'type="number" step="0.1" min="3" max="40"', 'For step length; otherwise the run\'s average speed is used.')}
        ${fld('hr', 'Mean heart rate (bpm)', 'type="number" step="1" min="60" max="225"')}
        ${fld('elev', 'Elevation gain (m)', 'type="number" step="1" min="0" max="10000"')}
        ${fld('bm', 'Body mass (kg)', 'type="number" step="0.1" min="30" max="200"')}
        ${fld('vo2', 'Steady-state VO2 (ml/kg/min, gas analyser only)', 'type="number" step="0.1" min="10" max="90"', 'Only this gives true running economy.')}
        ${fld('rer', 'RER (gas analyser)', 'type="number" step="0.01" min="0.6" max="1.4"')}</div>`)}
      <p class="helper">True running economy needs oxygen uptake from a gas analyser. Without it the report says "Not measured" and uses labelled proxies (heart rate, video cadence and bounce).</p>`;
  }

  // ---- lab report PDFs (owner 2026-12-05 22:14Z: the coach only uploads the PDF; the server reads it)
  // Parts where the coach only uploads a file and Atlas reads it (owner 2026-12-05: lab PDFs, then the morning recording)
  const FILE_ONLY = {recovery_blood: {noun: 'lab report', label: 'Lab report PDF', accept: '.pdf,application/pdf'},
    lab_pdf: {noun: 'lab report', label: 'Lab report PDF', accept: '.pdf,application/pdf'},
    injury_eeg: {noun: 'EEG recording', label: 'Resting EEG file (EDF, BDF or FIF)', accept: '.edf,.bdf,.fif'},
    morning_hr: {noun: 'recording', label: 'Morning recording (RR intervals or ECG)', accept: '.csv,.txt,.tsv'}};
  const filePicker = part => `<label class="field">${FILE_ONLY[part].label}<input id="ent-file" type="file" accept="${FILE_ONLY[part].accept}" required></label>`;
  const dateInName = n => { const x = n.match(/(20\d{2})[-_.]?(\d{2})[-_.]?(\d{2})/); return x ? `${x[1]}-${x[2]}-${x[3]}` : null; };
  async function saveFileEntry(athleteId, m, part, role) {
    const status = $('atlas-entry-status'), f = $('ent-file').files[0];
    if (!f) { status.textContent = `Choose the ${FILE_ONLY[part].label.toLowerCase()}.`; status.className = 'import-status error'; return; }
    $('atlas-entry-save').disabled = true; status.textContent = 'Reading the file…'; status.className = 'import-status';
    let shelf = null;
    try {
      let d, protocol, label;
      if (part === 'injury_eeg') {
        d = val('date') || dateInName(f.name); protocol = `rest_${val('eyes') || 'eyes_closed'}`;
        label = `Resting EEG ${d || ''} (${(val('eyes') || 'eyes_closed').replace('_', ' ')})`;
      } else if (part === 'morning_hr') {      // the server reads the date from the file; the name gives the shelf a date early
        d = dateInName(f.name); protocol = `${val('position') || 'supine'}_waking`;
        label = `Morning recording ${d || '(date not in the file name)'}`;
      } else {
        const fd0 = new FormData(); fd0.append('upload', f);
        const r = await api('/v3/labpdf/extract', {method: 'POST', body: fd0});      // only for the shelf's date and name
        d = r.draw_date && !r.draw_date.ambiguous ? r.draw_date.iso : null;
        protocol = ((m.adapter.settings || []).find(x => x.id === 'protocol') || {}).default || 'lab_report';
        label = `Lab report ${d || '(draw date not read)'}`;
      }
      shelf = await post('/v3/shelves', {athlete_id: athleteId, pipeline_id: st.pipeline.id, module_id: m.id, role, protocol, label, measurement_date: d});
      const fd = new FormData(); fd.append('uploads', f);
      await api(`/v3/shelves/${shelf.id}/files`, {method: 'POST', body: fd});
      $('atlas-entry-dialog').close(); notify(`Saved: ${label} (${role}).`, 'success');
      if (role === 'testing') await autoProcess(athleteId, m, label, protocol).catch(e => notify(`Saved, but processing did not start: ${e.message}`, 'error'));
    } catch (e) {
      if (shelf) await api('/v3/shelves/' + shelf.id, {method: 'DELETE'}).catch(() => null);
      status.textContent = e.message; status.className = 'import-status error'; $('atlas-entry-save').disabled = false;
    }
    await loadDirectory();
  }
  const val = id => { const el = $('ent-' + id); return el && el.value !== '' ? el.value : null; };
  const numv = id => val(id) === null ? null : +val(id);
  function seconds(s) {
    if (!s) return null;
    const p = s.split(':').map(Number);
    if (p.some(x => !Number.isFinite(x))) return null;
    return p.reduce((acc, x) => acc * 60 + x, 0);
  }
  function rows() {
    return [...document.querySelectorAll('#ent-rows [data-row]')].map(r => Object.fromEntries([...r.querySelectorAll('input')].map(i => [i.dataset.k, i.value === '' ? null : +i.value])))
      .filter(r => Object.values(r).some(v => v !== null));
  }
  function buildEntry(part, m) {
    const date = val('date');
    if (part === 'strength') {
      let ex = val('exercise');
      if (ex === 'other') { const name = (val('other') || '').trim().toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^_|_$/g, ''); if (!name) throw new Error('Name the exercise.'); ex = 'other_' + name.slice(0, 33); }
      const label = ex.startsWith('other_') ? ex.slice(6).replaceAll('_', ' ') : (m.adapter.entry_options.exercises.find(x => x.id === ex) || {}).label;
      remember({p04_exercise: ex.startsWith('other_') ? st.last.p04_exercise : ex});
      if (numv('weight') === null) throw new Error('Type the weight.');
      return {entry: {date, exercise: ex, weight_kg: numv('weight'), reps: numv('reps')}, protocol: ex, label: `${label} ${numv('weight')} kg ${date}`};
    }
    if (part === 'event') {
      const sport = val('sport'), kind = (m.adapter.entry_options.sports.find(x => x.id === sport) || {}).kind, ev = (val('event') || '').trim();
      if (!ev) throw new Error('Name the event.');
      remember({p11_sport: {...(st.last.p11_sport || {}), [st.entryAthlete]: sport}, p11_event: {...(st.last.p11_event || {}), [st.entryAthlete]: ev}});
      const protocol = `${sport}_${ev.toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^_|_$/g, '').slice(0, 40)}`;
      if (kind === 'lift') {
        if (numv('kg') === null) throw new Error('Type the weight lifted.');
        return {entry: {date, sport, event: ev, weight_kg: numv('kg'), reps: numv('reps')}, protocol, label: `${ev} ${numv('kg')} kg${numv('reps') ? ' x ' + numv('reps') : ''} ${date}`};
      }
      const tx = val('time'), secs = tx === null ? null : (tx.includes(':') ? seconds(tx) : +tx);
      if (!(secs > 0)) throw new Error('Type the time (h:mm:ss, mm:ss or seconds).');
      return {entry: {date, sport, event: ev, distance_m: numv('dist'), time_s: secs}, protocol, label: `${ev} ${tx} ${date}`};
    }
    if (part === 'injury_screen') {
      const vals = Object.fromEntries((m.adapter.entry_options.fields || []).map(x => [x.id, numv(x.id)]));
      if (Object.values(vals).every(x => x === null)) throw new Error('Type at least one test result.');
      return {entry: {date, ...vals, device: val('device') || '', previous_injury: val('prev') || ''}, protocol: 'screen_standard',
              label: `Screening ${date} · ${Object.values(vals).filter(x => x !== null).length} test value(s)`};
    }
    if (part === 'conditions') {
      const pb = document.querySelector('[data-place="place"]'), setting = val('setting') || 'outdoor';
      if ($('ent-place').value.trim() && !pb.dataset.pid) throw new Error('Pick the place from the list.');
      const w = {temp_c: numv('temp'), rh_pct: numv('rh'), wind_ms: numv('wind'), precip_mm: numv('rain'), cloud_pct: numv('cloud')};
      if (st.wx) Object.assign(w, {source: 'met_norway', forecast_time: st.wx.forecast_time, fetched_at: st.wx.fetched_at});
      let flight = null;
      if (!$('ent-flight').hidden) {
        const f = document.querySelector('[data-place="from"]'), t = document.querySelector('[data-place="to"]');
        if (!f.dataset.pid || !t.dataset.pid) throw new Error('Pick the start and end city of the flight from the lists.');
        if (!val('dep') || !val('arr')) throw new Error('Enter the local departure and arrival times.');
        flight = {from_id: f.dataset.pid, to_id: t.dataset.pid, depart_local: val('dep'), arrive_local: val('arr')};
      }
      if (w.temp_c === null && !flight && numv('jl') === null) throw new Error('Source or type the weather, or add a flight.');
      if (pb.dataset.pid) remember({p08_place: {...(st.last.p08_place || {}), [st.entryAthlete]: {id: pb.dataset.pid, label: pb.dataset.label}}});
      const where = pb.dataset.label ? pb.dataset.label.split(',')[0] : '';
      return {entry: {date, setting, place_id: pb.dataset.pid || null, place: pb.dataset.label || '', weather: w, flight, jet_lag_rating: numv('jl')},
              protocol: `conditions_${setting}`,
              label: `${where || 'Conditions'} ${date}${w.temp_c !== null ? ` · ${w.temp_c} °C ${w.rh_pct ?? '?'} %` : ''}${flight ? ' · flight' : ''}`};
    }
    if (part === 'intake') {
      const items = [...document.querySelectorAll('#ent-foods [data-food-row]')].map(r => ({fdc_id: r.dataset.fdc || '', name: r.querySelector('[data-k=name]').value.trim(), grams: r.querySelector('[data-k=grams]').value === '' ? null : +r.querySelector('[data-k=grams]').value}))
        .filter(x => x.name || x.grams !== null);
      if (!items.length) throw new Error('Add at least one food with its grams.');
      const bad = items.find(x => !x.fdc_id); if (bad) throw new Error(`Pick "${bad.name || 'the food'}" from the list so Atlas knows which food it is.`);
      const noG = items.find(x => !(x.grams > 0)); if (noG) throw new Error(`Type the grams for ${noG.name}.`);
      if (numv('bm') === null) throw new Error('Type the body weight.');
      if (numv('bf') !== null && !val('bfm')) throw new Error('Say how body fat % was measured.');
      const dt = val('daytype') || 'training';
      remember({p07_sex: {...(st.last.p07_sex || {}), [st.entryAthlete]: val('sex') || ''}, p07_bfm: {...(st.last.p07_bfm || {}), [st.entryAthlete]: val('bfm') || ''}});
      const kcal = Math.round(foodTotal().kcal);
      return {entry: {date, body_mass_kg: numv('bm'), body_fat_pct: numv('bf'), body_fat_method: val('bfm'), sex: val('sex'), day_type: dt, foods: items},
              protocol: `day_${dt}`, label: `${dt[0].toUpperCase() + dt.slice(1)} day ${date} · ${numv('bm')} kg · ${kcal} kcal`};
    }
    if (part === 'sleep') {
      const sl = val('sleep'), h = sl === null ? null : (sl.includes(':') ? seconds(sl) / 60 : +sl);
      if (sl !== null && !(h > 0)) throw new Error('Type hours asleep as h:mm (7:30) or hours (7.5).');
      const setting = val('setting') || 'home';
      return {entry: {date, bedtime: val('bed'), wake_time: val('wake'), sleep_h: h === null ? null : Math.round(h * 100) / 100,
                      latency_min: numv('lat'), awakenings: numv('awk'), quality: numv('quality'), setting},
              protocol: `night_${setting}`, label: `Night to ${date}${h ? ` · ${Math.round(h * 10) / 10} h asleep` : ''}`};
    }
    if (part === 'wellness') {
      const items = Object.fromEntries((m.adapter.entry_options.items || []).map(i => [i.id, numv(i.id)]));
      if (Object.values(items).some(x => x === null)) throw new Error('Rate all five items.');
      const total = Object.values(items).reduce((a, b) => a + b, 0);
      return {entry: {date, ...items}, protocol: 'mclean_5item', label: `Wellness ${date} · ${total}/25`};
    }
    if (part === 'soreness') {
      const items = Object.fromEntries((m.adapter.entry_options.items || []).map(i => [i.id, numv(i.id)]));
      if (items.overall === null) throw new Error('Rate overall muscle soreness (0-10).');
      return {entry: {date, ...items}, protocol: 'pss_0_10', label: `Soreness ${date} · ${items.overall}/10`};
    }
    if (part === 'perceived_recovery') {
      if (numv('prs') === null) throw new Error('Rate how recovered the athlete feels (0-10).');
      return {entry: {date, prs: numv('prs')}, protocol: 'prs_0_10', label: `Perceived recovery ${date} · ${numv('prs')}/10`};
    }
    if (!$('ent-video')?.files?.[0]) throw new Error('Add the video of the athlete running.');
    if (part === 'sprint') {
      const d = numv('distance'), start = val('start'), timing = val('timing');
      return {entry: {date, distance_m: d, time_s: numv('time'), start, timing, time_offset_s: numv('offset') || 0, body_mass_kg: numv('bm'),
                      height_m: numv('height'), temperature_c: numv('temp'), wind_m_s: numv('wind') || 0, video_phase: val('phase'), splits: rows()},
              protocol: `${d}m_${start}_${timing}`, label: `${d} m sprint ${date}`};
    }
    const km = numv('km'), dur = seconds(val('dur')), effort = val('effort'), surface = val('surface');
    if (!dur) throw new Error('Enter the time as h:mm:ss or mm:ss.');
    return {entry: {date, distance_m: km === null ? null : Math.round(km * 1000), duration_s: dur, avg_hr_bpm: numv('hr'), effort, surface,
                    elevation_gain_m: numv('elev'), body_mass_kg: numv('bm'), steady_vo2_ml_kg_min: numv('vo2'), rer: numv('rer'), video_speed_kmh: numv('vspeed')},
            protocol: `${effort}_run_${surface}`, label: `${km} km ${effort.replace('_', ' ')} run ${date}`};
  }
  function openEntry(athleteId, mid, role) {
    const m = modById(mid), part = m.adapter.entry_form;
    $('atlas-entry-context').textContent = `${st.pipeline.id} · ${m.name.toUpperCase()} · ${role.toUpperCase()}`;
    st.entryAthlete = athleteId;
    $('atlas-entry-title').textContent = part === 'checkin' ? `Send ${role} check-in` : FILE_ONLY[part] ? `Upload ${role} ${FILE_ONLY[part].noun}: ${m.name}` : `Enter ${role} session: ${m.name}`;
    $('atlas-entry-body').innerHTML = entryForm(part, m);
    $('atlas-entry-status').textContent = ''; $('atlas-entry-status').className = 'import-status';
    $('atlas-entry-save').disabled = false; $('atlas-entry-save').textContent = part === 'checkin' ? 'Send' : FILE_ONLY[part] ? 'Upload and read' : 'Save session';
    $('atlas-entry-save').hidden = false; $('atlas-entry-cancel').textContent = 'Cancel';
    const ex = $('ent-exercise'); if (ex) ex.addEventListener('change', () => { $('ent-other').disabled = ex.value !== 'other'; });
    if (part === 'intake') wireFoods();
    if (part === 'conditions') { st.wx = null; wirePlaces(); }
    if (part === 'event') {
      const kinds = Object.fromEntries((m.adapter.entry_options.sports || []).map(x => [x.id, x.kind]));
      const what = Object.fromEntries((m.adapter.entry_options.sports || []).map(x => [x.id, x.video || '']));
      const sync = () => { const lift = kinds[$('ent-sport').value] === 'lift'; $('ent-lift').hidden = !lift; $('ent-timed').hidden = lift; $('ent-video-what').textContent = what[$('ent-sport').value] || ''; };
      $('ent-sport').addEventListener('change', sync); sync();
    }
    $('ent-add-row')?.addEventListener('click', () => { const n = document.querySelectorAll('#ent-rows [data-row]').length + 1; $('ent-rows').insertAdjacentHTML('beforeend', splitRow()); });
    const dlg = $('atlas-entry-dialog'), close = () => dlg.close();
    $('atlas-entry-close').onclick = close; $('atlas-entry-cancel').onclick = close;
    $('atlas-entry-form').onsubmit = e => { e.preventDefault(); part === 'checkin' ? sendCheckin(athleteId, role) : FILE_ONLY[part] ? saveFileEntry(athleteId, m, part, role) : saveEntry(athleteId, m, part, role); };
    dlg.showModal();
  }
  async function saveEntry(athleteId, m, part, role) {
    const status = $('atlas-entry-status');
    let built;
    try { built = buildEntry(part, m); } catch (e) { status.textContent = e.message; status.className = 'import-status error'; return; }
    $('atlas-entry-save').disabled = true; status.textContent = 'Saving and checking…'; status.className = 'import-status';
    let shelf = null;
    try {
      shelf = await post('/v3/shelves', {athlete_id: athleteId, pipeline_id: st.pipeline.id, module_id: m.id, role, protocol: built.protocol.slice(0, 40), label: built.label.slice(0, 120), measurement_date: built.entry.date});
      const fd = new FormData();
      const stamp = (built.entry.date || today()).replaceAll('-', '');
      fd.append('uploads', new File([JSON.stringify({atlas_entry: `${st.pipeline.id.toLowerCase()}.${part}/1`, ...built.entry}, null, 1)], `${part}_entry_${stamp}.json`, {type: 'application/json'}));
      const vid = $('ent-video')?.files?.[0]; if (vid) fd.append('uploads', vid);
      await api(`/v3/shelves/${shelf.id}/files`, {method: 'POST', body: fd});
      $('atlas-entry-dialog').close(); notify(`Saved: ${built.label} (${role}, compared with ${built.protocol}).`, 'success');
      if (role === 'testing') await autoProcess(athleteId, m, built.label, built.protocol.slice(0, 40)).catch(e => notify(`Saved, but processing did not start: ${e.message}`, 'error'));
    } catch (e) {
      if (shelf) await api('/v3/shelves/' + shelf.id, {method: 'DELETE'}).catch(() => null);   // no empty shelf left behind
      status.textContent = e.message; status.className = 'import-status error'; $('atlas-entry-save').disabled = false;
    }
    await loadDirectory();
  }

  // A saved testing session is processed straight away (owner 2026-12-05): the video is pose-tracked and the
  // session compared with that athlete's baselines of the same exercise / event / session type.
  async function autoProcess(athleteId, m, label, protocol) {
    const body = {mode: 'athlete', target_id: athleteId, pipeline_id: st.pipeline.id, module_id: m.id, params: {}};
    const v = await post('/v3/jobs/validate', body);
    const mine = (v.plans || []).some(p => p.protocol === protocol);
    if (!v.eligible || !mine) {
      const why = [...(v.reasons || []), ...(v.blocked || []).flatMap(b => b.reasons || [])].join(' ');
      notify(`Saved ${label}. Not processed yet: ${mine && why ? why : 'it needs at least 2 baseline sessions of the same kind (same exercise, event or session type) for this athlete.'}`, 'normal');
      return;
    }
    const r = await post('/v3/jobs', body);
    notify(`Saved ${label}. ${['sprint', 'endurance'].includes(m.adapter.entry_form) ? 'Analysing the video and comparing it' : 'Comparing it'} with the baselines…`, 'success');
    pollJob(r.id, label);
  }

  document.addEventListener('dragstart', e => {
    const el = e.target.closest?.('[data-drag]'); if (!el) return;
    e.dataTransfer.setData(MIME, el.dataset.drag); e.dataTransfer.effectAllowed = 'copy';
  });
  function attachDrop(el, cb) {
    el.addEventListener('dragover', e => { if ([...e.dataTransfer.types].includes(MIME)) { e.preventDefault(); el.classList.add('drag-over'); } });
    el.addEventListener('dragleave', () => el.classList.remove('drag-over'));
    el.addEventListener('drop', e => { el.classList.remove('drag-over'); const d = e.dataTransfer.getData(MIME); if (d) { e.preventDefault(); safe(() => cb(JSON.parse(d))); } });
  }

  // ------------------------------------------------------------------ processing
  function clearTarget() { st.target = null; st.validation = null; $('atlas-validation').innerHTML = ''; $('atlas-run').disabled = true; $('atlas-drop-title').textContent = 'Drop a shelf, athlete or team here'; }
  async function chooseTarget(obj) {
    if (obj.pipeline_id === st.pipeline.id && obj.module_id && obj.module_id !== st.module.id && modById(obj.module_id) && RUNNABLE.includes(modById(obj.module_id).status)) {
      st.pending = obj; location.hash = `#pipeline/${st.pipeline.id}/${obj.module_id}`; return;   // switch to that part, then select it
    }
    if (obj.pipeline_id && (obj.pipeline_id !== st.pipeline.id || obj.module_id !== st.module.id)) {
      $('atlas-validation').innerHTML = `<p class="error-text">Wrong sub-pipeline: this item belongs to ${esc(obj.pipeline_id)} / ${esc(obj.module_id)}. It is not converted.</p>`; $('atlas-run').disabled = true; return;
    }
    const mode = obj.kind === 'shelf' ? 'single' : obj.kind;
    if (!['single', 'athlete', 'team'].includes(mode)) { $('atlas-validation').innerHTML = '<p class="error-text">Drop a shelf, an athlete or a team.</p>'; return; }
    $('atlas-mode').value = mode;
    st.target = {mode, id: obj.id};
    await revalidate();
  }
  async function revalidate() {
    if (!st.target) return;
    const mode = $('atlas-mode').value;
    if (mode !== st.target.mode) { $('atlas-validation').innerHTML = `<p class="warning-text">The selected item is a ${st.target.mode === 'single' ? 'shelf' : st.target.mode}. Choose the matching mode or drop another item.</p>`; $('atlas-run').disabled = true; return; }
    const v = await post('/v3/jobs/validate', {mode, target_id: st.target.id, pipeline_id: st.pipeline.id, module_id: st.module.id, params: params()});
    st.validation = v;
    const plans = v.plans || [];
    $('atlas-drop-title').textContent = plans.length === 1 ? `${plans[0].athlete_name}: ${plans[0].test_label || 'no testing shelf'}` : `${plans.length} eligible athlete(s)`;
    $('atlas-validation').innerHTML = (v.eligible ? '<p class="ok-text">Eligible. Compatibility checked by the server.</p>' : '')
      + (v.reasons || []).map(r => `<p class="error-text">${esc(r)}</p>`).join('')
      + plans.map(p => `<p class="helper">${esc(p.athlete_name)} · test: ${esc(p.test_label || '–')} · baselines: ${p.baseline_shelf_ids.length}${(p.excluded || []).length ? ' · excluded: ' + p.excluded.map(x => esc(x.label + ' (' + x.reason + ')')).join(', ') : ''}</p>`).join('')
      + (v.blocked || []).map(b => `<p class="warning-text">Blocked: ${esc(b.athlete_name)}: ${esc(b.reasons.join(' '))}</p>`).join('');
    $('atlas-run').disabled = !v.eligible;
    $('atlas-run').textContent = `Run ${st.module.name.split(' ')[0]} pipeline`;
  }
  $('atlas-mode').addEventListener('change', () => safe(revalidate));
  attachDrop($('atlas-drop'), chooseTarget);
  $('atlas-run').addEventListener('click', () => safe(async () => {
    $('atlas-run').disabled = true;
    const r = await post('/v3/jobs', {mode: st.target.mode, target_id: st.target.id, pipeline_id: st.pipeline.id, module_id: st.module.id, params: params()});
    if (r.reused) notify('Same inputs and settings as an existing run: showing that result instead of recomputing.', 'success');
    pollJob(r.id);
  }));
  async function pollJob(id, autoLabel = null) {
    const j = await api('/v3/jobs/' + id);
    const links = (j.report_ids || []).map(rid => `<a class="secondary-button small-btn" href="#reports" data-open-report="${esc(rid)}">Open report</a>`).join(' ');
    const children = (j.result?.children || []).map(c => `<li>${esc(c.athlete_name)}: ${badge(c.status)} ${esc(c.error || '')}</li>`).join('');
    $('atlas-progress').innerHTML = `<div class="report-meta"><p>Job ${badge(j.status)} · stage ${esc(j.stage || '')}</p>${j.error ? `<p class="error-text">${esc(j.error)}</p>` : ''}${children ? `<ul>${children}</ul>` : ''}<div class="actions">${links}${['failed', 'interrupted'].includes(j.status) ? `<button type="button" class="secondary-button small-btn" data-retry="${esc(j.id)}">Retry</button>` : ''}</div></div>`;
    if (['queued', 'running', 'generating_report'].includes(j.status)) setTimeout(() => safe(() => pollJob(id, autoLabel)), 1000);
    else {
      await loadDirectory(); $('atlas-run').disabled = !st.validation?.eligible;
      if (autoLabel) notify(j.status === 'completed' ? `${autoLabel}: report ready (Reports, or "Open report" under Processing).` : `${autoLabel}: processing ${j.status}. ${j.error || ''}`, j.status === 'completed' ? 'success' : 'error');
    }
  }
  $('atlas-progress').addEventListener('click', e => {
    const r = e.target.closest('[data-retry]'); if (r) safe(async () => { const j = await post(`/v3/jobs/${r.dataset.retry}/retry`, {}); pollJob(j.id); });
    const o = e.target.closest('[data-open-report]'); if (o) { st.openReport = o.dataset.openReport; }
  });

  // ------------------------------------------------------------------ import dialog (per-pipeline connector)
  function findShelf(id) { for (const t of st.directory.teams) for (const a of t.athletes) { const s = a.shelves.find(x => x.id === id); if (s) return {t, a, s}; } return null; }
  function openImport(shelfId) {
    const hit = findShelf(shelfId); if (!hit) return;
    const {t, a, s} = hit;
    const m = modById(s.module_id) || st.module;
    const ad = m.adapter || {};
    const providers = m.providers || [];
    const isHRV = m.id === 'hrv';
    const downloads = providers.find(p => p.kind === 'local_file');
    $('atlas-import-context').textContent = `${st.pipeline.id} ${st.pipeline.name.toUpperCase()} / ${m.name.toUpperCase()}`;
    $('atlas-import-title').textContent = `Import into ${s.label}`;
    $('atlas-import-body').innerHTML = `<p class="helper">Locked context: team <strong>${esc(t.name)}</strong> · athlete <strong>${esc(a.name)}</strong> · shelf <strong>${esc(s.label)}</strong> (${esc(s.role)}, protocol ${esc(s.protocol)}).</p>
      <h3 class="atlas-import-h">Data this part accepts</h3>${acceptsHTML(m, false)}
      <p class="helper">Every upload is checked before the shelf turns Ready. If a file does not match, nothing is added and the reason is shown below.</p>
      <div class="import-source-options">
      <button type="button" class="source-option" id="imp-dataset"><strong>◇ Public dataset (link + dataset ID)</strong><small>Fetch a real record from a connected public dataset. The manifest is read from the source and published checksums are verified.</small></button>
      ${(ad.fixtures || []).length ? `<button type="button" class="source-option" id="imp-fixture"><strong>◈ Synthetic fixture (labelled)</strong><small>Known-answer test data, not a real athlete. Reports made from it are marked SYNTHETIC.</small></button>` : ''}
      <button type="button" class="source-option" id="imp-downloads"><strong>↓ Downloads</strong><small>${esc(isHRV ? 'RR interval CSV/TXT, raw single-lead ECG CSV (ecg_mv column, "# fs_hz: 250" line), or a WFDB header (.hea) with its beat annotation file.' : (ad.intake_note || downloads?.name || ''))}</small></button></div>
      ${providers.filter(p => p.status === 'planned').map(p => `<p class="helper">Planned: ${esc(p.name)} (not connected; needs ${p.kind === 'app' ? 'provider approval' : 'review'}).</p>`).join('')}
      <div id="imp-panel"></div>`;
    $('imp-dataset').addEventListener('click', () => safe(() => datasetPanel(s, m)));
    $('imp-fixture')?.addEventListener('click', () => fixturePanel(s, ad));
    $('imp-downloads').addEventListener('click', () => downloadsPanel(s, isHRV ? '.csv,.txt,.tsv,.hea,.ecg,.atr,.qrs,.ann,.ari,.beat' : ad.accept));
    $('atlas-import-dialog').showModal();
  }
  function fixturePanel(s, ad) {
    $('imp-panel').innerHTML = `<label class="field">Fixture <select id="imp-fixture-id">${ad.fixtures.map(f => `<option value="${esc(f.id)}">${esc(f.label)}</option>`).join('')}</select></label>
      <p class="helper">Synthetic fixtures replace the files on this shelf. They exist to verify parsing, units and calculations.</p>
      <div class="dialog-actions"><button type="button" class="primary-button" id="imp-fixture-go">Load fixture</button></div><p id="imp-status" class="import-status" role="status"></p>`;
    $('imp-fixture-go').addEventListener('click', () => safe(async () => {
      try {
        const r = await post(`/v3/shelves/${s.id}/fixture`, {fixture_id: $('imp-fixture-id').value});
        $('imp-status').textContent = `Loaded and validated. Shelf status: ${r.shelf.status}.`; $('imp-status').className = 'import-status success';
      } catch (e) { $('imp-status').textContent = e.message; $('imp-status').className = 'import-status error'; }
      await loadDirectory();
    }));
  }
  $('atlas-import-close').addEventListener('click', () => $('atlas-import-dialog').close());
  // Public-dataset connector: a link (landing page, file URL or DOI) and a dataset ID resolve to a connected dataset.
  async function datasetPanel(s, m) {
    const list = (await api(`/v3/datasets?module_id=${encodeURIComponent(m.id)}`)).datasets;
    if (!list.length) { $('imp-panel').innerHTML = '<p class="helper">No public dataset is connected for this part yet.</p>'; return; }
    $('imp-panel').innerHTML = `<label class="field">Connected dataset <select id="ds-pick">${list.map(d => `<option value="${esc(d.id)}">${esc(d.title)}${d.research_only ? ' (research use only)' : ''}</option>`).join('')}</select></label>
      <div class="atlas-settings-grid"><label class="field">Dataset link <input id="ds-link" maxlength="300"></label><label class="field">Dataset ID <input id="ds-id" maxlength="40"></label></div>
      <div class="dialog-actions"><button type="button" class="secondary-button" id="ds-resolve">Resolve link</button></div>
      <div id="ds-info"></div><p id="imp-status" class="import-status" role="status" hidden></p>`;
    const fill = () => { const d = list.find(x => x.id === $('ds-pick').value); $('ds-link').value = d.landing_url; $('ds-id').value = d.id; $('ds-info').innerHTML = ''; };
    $('ds-pick').addEventListener('change', fill); fill();
    $('ds-resolve').addEventListener('click', () => safe(async () => {
      const status = $('imp-status');
      let d;
      try { d = await post('/v3/datasets/resolve', {link: $('ds-link').value, dataset_id: $('ds-id').value || null, module_id: m.id}); }
      catch (e) { status.hidden = false; status.textContent = e.message; status.className = 'import-status error'; return; }
      status.hidden = true;
      $('ds-info').innerHTML = `<div class="dataset-summary"><strong>${esc(d.title)} · ${esc(d.version)}</strong>
          <small>${esc(d.record_note)}</small><small>${esc(d.athlete_note)}</small>
          <small>Files and data types: ${esc(d.inputs[m.id] || '')}</small><small>${esc(d.checksum_note)}</small>
          <small>Licence: <a href="${esc(d.license_url)}" target="_blank" rel="noopener">${esc(d.license)}</a> ${/^https:/.test(d.landing_url) ? ` · <a href="${esc(d.landing_url)}" target="_blank" rel="noopener">Dataset page</a>` : ' · generated by Atlas, nothing downloaded'}</small></div>
        ${d.research_only ? `<div class="atlas-license-warning"><strong>Research use only. Off until you acknowledge it.</strong><p>${esc(d.terms)}</p><label><input type="checkbox" id="ds-ack"> I have read the licence and will use these files for research only, without sharing them.</label></div>` : `<p class="helper">${esc(d.terms)}</p>`}
        <div class="dialog-actions"><button type="button" class="secondary-button" id="ds-load" ${d.research_only ? 'disabled' : ''}>List records</button></div><div id="ds-records"></div>`;
      $('ds-ack')?.addEventListener('change', e => { $('ds-load').disabled = !e.target.checked; });
      $('ds-load').addEventListener('click', () => safe(async () => {
        const ack = !!$('ds-ack')?.checked;
        $('ds-records').innerHTML = '<p class="helper">Reading the manifest and fetching the dataset files (first time only, then cached on this server)…</p>';
        let r;
        try { r = await api(`/v3/datasets/${encodeURIComponent(d.id)}/records?module_id=${encodeURIComponent(m.id)}&acknowledge_license=${ack}`); }
        catch (e) { $('ds-records').innerHTML = `<p class="import-status error">${esc(e.message)}</p>`; return; }
        const opts = recs => recs.slice(0, 400).map(x => `<option value="${esc(x.id)}">${esc(x.label)}</option>`).join('');
        $('ds-records').innerHTML = `<label class="field">Record (${r.records.length} in the manifest) <input id="ds-filter" placeholder="Filter records"><select id="ds-record" size="6">${opts(r.records)}</select></label>
          <div class="dialog-actions"><button type="button" class="primary-button" id="ds-go">Import record</button></div>`;
        $('ds-record').selectedIndex = 0;
        seriesPanel(s, m, d, ack);
        $('ds-filter').addEventListener('input', e => { const q = e.target.value.toLowerCase(); $('ds-record').innerHTML = opts(r.records.filter(x => x.label.toLowerCase().includes(q))); $('ds-record').selectedIndex = 0; });
        $('ds-go').addEventListener('click', () => safe(async () => {
          const rec = $('ds-record').value; if (!rec) return;
          $('ds-go').disabled = true; status.hidden = false; status.className = 'import-status'; status.textContent = `Importing ${rec}…`;
          try {
            const imp = await post('/v3/imports', {shelf_id: s.id, provider: 'dataset', dataset: d.id, record: rec, link: $('ds-link').value, acknowledge_license: ack});
            for (;;) { const i = await api('/v3/imports/' + imp.id); if (i.status !== 'importing') { status.textContent = i.status === 'ready' ? `Imported ${rec}, converted and validated. Shelf is ready.` : 'Import failed: ' + i.error; status.className = 'import-status ' + (i.status === 'ready' ? 'success' : 'error'); break; } await new Promise(res => setTimeout(res, 800)); }
          } catch (e) { status.textContent = e.message; status.className = 'import-status error'; }
          $('ds-go').disabled = false; await loadDirectory();
        }));
      }));
    }));
  }
  // Repeated sessions of one person: earlier sessions go to Baseline shelves, the latest to a Testing shelf.
  async function seriesPanel(s, m, d, ack) {
    if (!d.series_note) { $('ds-records').insertAdjacentHTML('beforeend', `<p class="helper">${esc(d.athlete_note)}</p>`); return; }
    let r;
    try { r = await api(`/v3/datasets/${encodeURIComponent(d.id)}/participants?module_id=${encodeURIComponent(m.id)}&acknowledge_license=${ack}`); }
    catch (e) { return; }
    if (!r.participants.length) return;
    const box = document.createElement('div');
    box.className = 'dataset-series';
    box.innerHTML = `<h3 class="atlas-import-h">Repeated sessions of one person</h3>
      <p class="helper">Imports every session of the chosen person into this athlete: earlier sessions on Baseline shelves (oldest first), the latest on a Testing shelf, protocol <code>${esc(d.protocols?.[m.id] || 'resting')}</code>. ${esc(d.series_note)}</p>
      <label class="field">Person (${r.participants.length} with 2 or more sessions) <select id="ds-person">${r.participants.map(p => `<option value="${esc(p.participant)}">${esc(p.label)}</option>`).join('')}</select></label>
      <div class="dialog-actions"><button type="button" class="primary-button" id="ds-series-go">Import all sessions of this person</button></div><p id="ds-series-status" class="import-status" role="status"></p>`;
    $('ds-records').appendChild(box);
    $('ds-series-go').addEventListener('click', () => safe(async () => {
      const out = $('ds-series-status'); $('ds-series-go').disabled = true; out.className = 'import-status'; out.textContent = 'Creating shelves and importing…';
      try {
        const res = await post(`/v3/datasets/${encodeURIComponent(d.id)}/series`, {athlete_id: s.athlete_id, module_id: m.id, participant: $('ds-person').value, link: $('ds-link').value, acknowledge_license: ack});
        for (;;) {
          const all = await Promise.all(res.shelves.map(x => api('/v3/imports/' + x.import_id)));
          const left = all.filter(i => i.status === 'importing').length, failed = all.filter(i => i.status === 'failed');
          out.textContent = `${res.baselines} baseline + 1 testing session: ${all.length - left} of ${all.length} imported${failed.length ? `, ${failed.length} failed (${failed[0].error})` : ''}.`;
          if (!left) break; await new Promise(ok => setTimeout(ok, 1000));
        }
        const short = res.baselines < res.min_baseline_sessions_for_deviation;
        out.className = 'import-status ' + (short ? 'error' : 'success');
        if (short) out.textContent += ` Only ${res.baselines} baseline session(s): the report shows the values, but a deviation (z, flag) needs ${res.min_baseline_sessions_for_deviation}.`;
      } catch (e) { out.textContent = e.message; out.className = 'import-status error'; }
      $('ds-series-go').disabled = false; await loadDirectory();
    }));
  }
  function downloadsPanel(s, accept) {
    $('imp-panel').innerHTML = `<input type="file" id="imp-files" multiple accept="${esc(accept || '')}"><p id="imp-status" class="import-status" role="status"></p>`;
    $('imp-files').addEventListener('change', () => safe(async () => {
      const fd = new FormData(); for (const f of $('imp-files').files) fd.append('uploads', f);
      $('imp-status').textContent = 'Uploading and checking…'; $('imp-status').className = 'import-status';
      try {
        const r = await api(`/v3/shelves/${s.id}/files`, {method: 'POST', body: fd});
        $('imp-status').textContent = `Stored ${r.stored.length} file(s). Shelf status: ${r.shelf.status}${r.shelf.missing.length ? ' (missing ' + r.shelf.missing.join('; ') + ')' : ''}.`;
        $('imp-status').className = 'import-status success';
      } catch (e) { $('imp-status').textContent = e.message; $('imp-status').className = 'import-status error'; $('imp-files').value = ''; }
      await loadDirectory();
    }));
  }

  // ------------------------------------------------------------------ reports
  const pipelineName = id => st.pipelines.find(p => p.id === id)?.name || id;
  const moduleName = (pid, mid) => st.pipelines.find(p => p.id === pid)?.modules.find(m => m.id === mid)?.name || mid;
  function groupReports(data, keep) {
    const tree = [];
    for (const t of data.teams) {
      const athletes = data.athletes.filter(a => a.team_id === t.id).map(a => {
        const mine = data.reports.filter(r => r.athlete_id === a.id && keep(r));
        const pipes = {};
        for (const r of mine) { ((pipes[r.pipeline_id] ||= {})[r.module_id] ||= []).push(r); }
        return {a, pipes, n: mine.length};
      });
      tree.push({t, athletes});
    }
    return tree;
  }
  // Report folders: Team -> Athlete -> pipeline type -> longitudinal report, with a folder below it holding
  // one report per baseline file and one for the testing file. Single and AI reports sit beside them.
  const when = r => esc((r.created_at || '').slice(0, 16).replace('T', ' '));
  function reportRow(r, extra = '') {
    const meta = `${when(r)}${r.group_role === 'longitudinal' ? ' · longitudinal: z scores vs baseline' : r.group_role === 'baseline' ? ' · baseline file' : r.group_role === 'testing' ? ' · testing file' : ' · ' + esc(r.role)}`
      + `${r.revision > 1 ? ' · rev ' + r.revision : ''}${r.active ? '' : ' (earlier)'}${r.quality ? ' · quality ' + esc(r.quality) : ''}`
      + `${r.reference ? ` · shown from ${esc(r.reference_of.pipeline_id)}, not recomputed` : ''}${r.source === 'synthetic_fixture' ? ' · SYNTHETIC' : ''}${extra}`;
    const del = r.reference ? '' : `<button type="button" class="danger-icon" data-del-report="${esc(r.report_id)}" title="Delete this report" aria-label="Delete report ${esc(r.title)}">🗑</button>`;
    return `<div class="report-row"><button type="button" class="run-item${st.openReport === r.report_id ? ' active' : ''}" data-report="${esc(r.report_id)}"><strong>${esc(r.title)}</strong><small>${meta}</small></button>${del}</div>`;
  }
  function reportFolderBody(reps, kids) {
    const order = r => r.group_role === 'longitudinal' ? 0 : r.role === 'ai' ? 2 : 1;
    return reps.slice().sort((a, b) => order(a) - order(b)).map(r => {
      const files = (kids[r.report_id] || []).map((f, i) => [f, i]).sort(([a, i], [b, j]) => (a.group_role === 'testing') - (b.group_role === 'testing') || (a.created_at || '').localeCompare(b.created_at || '') || i - j).map(([f]) => f);
      if (!files.length) return reportRow(r);
      const nb = files.filter(f => f.group_role === 'baseline').length, nt = files.length - nb;
      return `<div class="longitudinal">${reportRow(r)}<details class="folder file-folder"${files.some(f => f.report_id === st.openReport) ? ' open' : ''}><summary>▸ Baseline and testing files <small class="small-count">${nb} baseline · ${nt} testing</small></summary><div class="folder-inner">${files.map(f => reportRow(f)).join('')}</div></details></div>`;
    }).join('');
  }
  async function loadReports() {
    if (!st.pipelines.length) await loadPipelines();
    const sel = $('report-filter-pipeline');
    if (sel.options.length === 1) sel.insertAdjacentHTML('beforeend', st.pipelines.filter(p => p.id !== 'P10').map(p => `<option value="${p.id}">${p.hidden ? '' : p.id + ' '}${esc(p.name)}</option>`).join(''));
    const data = await api('/v3/reports?include_files=true' + ($('report-filter-history').checked ? '&include_history=true' : ''));
    st.reports = data;
    const pf = sel.value, rf = $('report-filter-role').value;
    const kids = {};
    for (const r of data.reports) if (r.parent_id && !r.reference) (kids[r.parent_id] ||= []).push(r);
    // Owner 2026-12-06: AI reports (P10) live only at the bottom of the AI Analysis tab, not in Reports.
    const keep = r => !r.parent_id && r.pipeline_id !== 'P10' && (!pf || r.pipeline_id === pf) && (!rf || r.role === rf);
    const pending = data.pending_jobs;
    $('atlas-pending').hidden = !pending.length; $('atlas-pending').textContent = pending.length;
    $('atlas-jobs').hidden = !pending.length;
    $('atlas-jobs').innerHTML = pending.map(j => `<span class="status">${esc(j.pipeline_id)} ${esc(j.module_id)} · ${esc(j.status.replaceAll('_', ' '))}</span>`).join(' ');
    const tree = groupReports(data, keep);
    $('reports-tree').innerHTML = tree.map(({t, athletes}) => {
      const total = athletes.reduce((n, x) => n + x.n, 0);
      return `<details class="folder team-folder" open><summary><span>▱ ${esc(t.name)} <small class="small-count">${athletes.length} athlete(s) · ${total} report(s)</small></span>
        <button type="button" class="danger-icon" data-del-team="${esc(t.id)}" data-name="${esc(t.name)}" data-athletes="${athletes.length}" title="Delete this team" aria-label="Delete team ${esc(t.name)}">🗑</button></summary><div class="folder-inner">${athletes.map(({a, pipes, n}) => `
      <details class="folder athlete-folder" ${n ? 'open' : ''}><summary>♙ ${esc(a.name)} <small class="small-count">${n} report(s)</small></summary><div class="folder-inner">
      ${Object.entries(pipes).sort().map(([pid, mods]) => { const n = Object.values(mods).reduce((k, r) => k + r.length, 0);
        return `<details class="folder pipeline-folder" open><summary>📁 ${esc(pipelineName(pid))} <small class="small-count">${esc(pid)} · ${n} report(s)</small></summary><div class="folder-inner">${
        Object.entries(mods).sort(([a], [b]) => moduleName(pid, a).localeCompare(moduleName(pid, b))).map(([mid, reps]) => `<details class="folder part-folder-r" open><summary>📂 ${esc(moduleName(pid, mid))} <small class="small-count">${reps.length}</small></summary><div class="folder-inner">${reportFolderBody(reps, kids)}</div></details>`).join('')}</div></details>`; }).join('')
      || '<p class="helper">No reports for this athlete.</p>'}</div></details>`).join('') || '<p class="helper">No athletes in this team.</p>'}</div></details>`;
    }).join('') || '<div class="empty">No teams yet. Create one in any pipeline.</div>';
    if (st.openReport && data.reports.some(r => r.report_id === st.openReport)) showReport(st.openReport);
    else if (st.openReport) { st.openReport = null; $('report-preview').innerHTML = '<div class="empty">Select a report to preview the original HTML.</div>'; }
  }
  function showReport(id) {
    const r = st.reports?.reports.find(x => x.report_id === id); if (!r) return;
    st.openReport = id;
    document.querySelectorAll('#reports-tree [data-report]').forEach(b => b.classList.toggle('active', b.dataset.report === id));
    const download = r.source === 'neurobuddy' ? r.html_url : r.html_url + '?download=true';
    $('report-preview').innerHTML = `<div class="report-meta"><p><strong>${esc(r.title)}</strong></p>
      <p>${esc(r.pipeline_id)} ${esc(pipelineName(r.pipeline_id))} / ${esc(moduleName(r.pipeline_id, r.module_id))} · ${esc(r.role)} · revision ${r.revision}${r.active ? ' (active)' : ' (earlier)'}</p>
      ${r.parent_id ? `<p>Filed under the longitudinal report: <button type="button" class="link-button" data-report="${esc(r.parent_id)}">${esc(st.reports.reports.find(x => x.report_id === r.parent_id)?.title || 'open')}</button></p>` : ''}
      <p>Measured ${esc(r.measurement_date || 'not recorded')} · generated ${esc(r.created_at.slice(0, 19).replace('T', ' '))} · engine ${esc(r.engine_version)} · source ${esc(r.source || '–')} · quality ${esc(r.quality || '–')}</p>
      <div class="actions"><a class="primary-button small-btn" href="${esc(r.html_url)}" target="_blank" rel="noopener">Open original HTML</a><a class="secondary-button small-btn" href="${esc(download)}" download>Download</a><a class="secondary-button small-btn" href="${esc(r.evidence_url)}" target="_blank" rel="noopener">Evidence JSON</a></div></div>
      <iframe class="atlas-frame" title="${esc(r.title)}" sandbox="allow-scripts allow-popups" src="${esc(r.html_url)}"></iframe>`;
  }
  $('report-preview').addEventListener('click', e => { const b = e.target.closest('[data-report]'); if (b) showReport(b.dataset.report); });
  $('reports-tree').addEventListener('click', e => {
    const team = e.target.closest('[data-del-team]');
    if (team) {
      e.preventDefault(); e.stopPropagation();
      return safe(async () => {
        if (!confirm(`Delete team "${team.dataset.name}"?\n\nThis permanently deletes its ${team.dataset.athletes} athlete(s), all their uploaded files in every pipeline (EEG included) and every report. This cannot be undone.`)) return;
        await api('/v3/teams/' + team.dataset.delTeam, {method: 'DELETE'});
        await loadReports();
      });
    }
    const del = e.target.closest('[data-del-report]');
    if (del) {
      const r = st.reports?.reports.find(x => x.report_id === del.dataset.delReport); if (!r) return;
      const files = st.reports.reports.filter(x => x.parent_id === r.report_id).length;
      const msg = r.parent_id ? `Delete "${r.title}"?\n\nOnly this file report is removed. The longitudinal report and the uploaded files stay.`
        : `Delete "${r.title}"?\n\nThis removes the report${files ? `, the ${files} baseline and testing file report(s) in its folder` : ''} and its earlier revisions. Uploaded files stay, so you can run it again.`;
      return safe(async () => {
        if (!confirm(msg)) return;
        await api('/v3/reports/' + encodeURIComponent(r.report_id), {method: 'DELETE'});
        await loadReports();
      });
    }
    const b = e.target.closest('[data-report]'); if (b) showReport(b.dataset.report);
  });
  for (const id of ['report-filter-pipeline', 'report-filter-role', 'report-filter-history']) $(id).addEventListener('change', () => safe(loadReports));

  // ------------------------------------------------------------------ AI analysis
  async function loadAI() {
    if (!st.pipelines.length) await loadPipelines();
    const [data, status] = await Promise.all([api('/v3/reports'), api('/v3/ai/status')]);
    st.reports = data; st.aiStatus = status;
    $('atlas-ai-status').textContent = status.configured ? `AI backend: ${status.provider} (${status.endpoint_host || ''})` : 'AI backend: not configured';
    $('atlas-ai-status').className = status.configured ? 'header-chip' : 'not-connected';
    const tree = groupReports(data, r => r.pipeline_id !== 'P10');
    $('ai-tree').innerHTML = tree.map(({t, athletes}) => `<details class="folder team-folder" open><summary ${dragAttr({kind: 'team', id: t.id})}>▱ ${esc(t.name)}
      <button type="button" class="secondary-button small-btn" data-ai='${esc(JSON.stringify({kind: 'team', id: t.id, label: t.name}))}'>Select team</button></summary><div class="folder-inner">
      ${athletes.filter(x => x.n).map(({a, pipes}) => `<details class="folder athlete-folder" open><summary ${dragAttr({kind: 'athlete', id: a.id})}>♙ ${esc(a.name)}
        <button type="button" class="secondary-button small-btn" data-ai='${esc(JSON.stringify({kind: 'athlete', id: a.id, label: a.name}))}'>Drag all / Select</button></summary><div class="folder-inner">
        ${Object.entries(pipes).sort().map(([pid, mods]) => Object.entries(mods).map(([mid, reps]) => `<div class="group-heading">${esc(pid)} ${esc(moduleName(pid, mid))}</div>` + reps.map(r => `
          <div class="recording" ${dragAttr({kind: 'report', id: r.report_id, pipeline_id: r.pipeline_id, module_id: r.module_id})}><div class="recording-top"><strong>${esc(r.title)}</strong><span class="status">${esc(r.role === 'descriptive' ? 'descriptive' : r.role)}</span></div>
          <small>${esc(r.created_at.slice(0, 16).replace('T', ' '))}${r.pipeline_id === 'P10' ? ' · AI report, excluded from AI input by default' : ''}${r.reference ? ` · same report as ${esc(r.reference_of.pipeline_id)}, counted once` : ''}${r.source === 'synthetic_fixture' ? ' · SYNTHETIC' : ''}</small>
          <div class="actions"><button type="button" class="secondary-button small-btn" data-ai='${esc(JSON.stringify({kind: 'report', id: r.report_id, label: r.title + ' · ' + a.name}))}'>Select</button></div></div>`).join('')).join('')).join('')}
      </div></details>`).join('') || '<p class="helper">No reports yet.</p>'}</div></details>`).join('') || '<div class="empty">No reports yet.</div>';
    renderAISelection();
    renderAIReports();
  }
  // Owner 2026-12-06: the generated AI report is shown at the bottom of the AI Analysis page.
  function renderAIReports(pick) {
    const ai = (st.reports?.reports || []).filter(r => r.pipeline_id === 'P10' && !r.reference)
      .sort((a, b) => b.created_at.localeCompare(a.created_at));
    const frame = $('ai-report-frame');
    if (!ai.length) { $('ai-reports-list').innerHTML = '<p class="helper">No AI report yet. Select reports above and press Process with AI.</p>'; frame.hidden = true; return; }
    const cur = ai.find(r => r.report_id === pick) || ai.find(r => r.report_id === st.aiShown) || ai[0];
    st.aiShown = cur.report_id;
    $('ai-reports-list').innerHTML = ai.map(r => `<button type="button" class="${r.report_id === cur.report_id ? 'primary-button' : 'secondary-button'} small-btn" data-ai-show="${esc(r.report_id)}">${esc(r.title)} · ${esc(r.created_at.slice(0, 16).replace('T', ' '))}</button>`).join('')
      + ` <a href="/api/v3/reports/${esc(cur.report_id)}/html" target="_blank" rel="noopener">Open in a new tab</a>`
      + ` <button type="button" class="danger-icon" data-ai-del="${esc(cur.report_id)}" title="Delete this AI report" aria-label="Delete this AI report">🗑</button>`;
    const src = `/api/v3/reports/${encodeURIComponent(cur.report_id)}/html`;
    if (frame.getAttribute('src') !== src) frame.setAttribute('src', src);
    frame.hidden = false;
  }
  function labelFor(o) {
    if (o.label) return o.label;
    if (o.kind === 'team') return st.reports.teams.find(t => t.id === o.id)?.name || 'Team';
    if (o.kind === 'athlete') return st.reports.athletes.find(a => a.id === o.id)?.name || 'Athlete';
    return st.reports.reports.find(r => r.report_id === o.id)?.title || 'Report';
  }
  function addAI(o) {
    if (!['report', 'athlete', 'team'].includes(o.kind)) throw new Error('Drop a report, an athlete or a team.');
    if (!st.aiItems.some(x => x.kind === o.kind && x.id === o.id)) st.aiItems.push({kind: o.kind, id: o.id, label: labelFor(o)});
    st.aiPackages = null; renderAISelection();
  }
  function renderAISelection() {
    $('ai-selection').innerHTML = st.aiItems.map((x, i) => `<span class="atlas-chip">${esc(x.kind)}: ${esc(x.label)} <button type="button" data-ai-remove="${i}" aria-label="Remove ${esc(x.label)}">×</button></span>`).join('');
    const has = st.aiItems.length > 0;
    $('ai-preview').disabled = !has; $('ai-clear').disabled = !has; $('ai-download').disabled = !st.aiPackages;
    $('ai-process').disabled = !has || !st.aiStatus?.configured;
    $('ai-process').title = st.aiStatus?.configured ? '' : 'Configure the AI backend first (see docs/AI_ANALYSIS_API.md). Preview and download still work.';
  }
  $('ai-reports-list').addEventListener('click', e => {
    const d = e.target.closest('[data-ai-del]');
    if (d) return safe(async () => {
      if (!confirm('Delete this AI report? The pipeline reports it was made from stay.')) return;
      await api('/v3/reports/' + encodeURIComponent(d.dataset.aiDel), {method: 'DELETE'});
      st.aiShown = null; await loadAI();
    });
    const b = e.target.closest('[data-ai-show]'); if (b) renderAIReports(b.dataset.aiShow);
  });
  attachDrop($('ai-drop'), addAI);
  $('ai-tree').addEventListener('click', e => { const b = e.target.closest('[data-ai]'); if (b) { e.preventDefault(); safe(() => addAI(JSON.parse(b.dataset.ai))); } });
  $('ai-selection').addEventListener('click', e => { const b = e.target.closest('[data-ai-remove]'); if (b) { st.aiItems.splice(+b.dataset.aiRemove, 1); st.aiPackages = null; renderAISelection(); } });
  $('ai-clear').addEventListener('click', () => { st.aiItems = []; st.aiPackages = null; $('ai-summary').innerHTML = ''; $('ai-json').hidden = true; renderAISelection(); });
  const aiBody = () => ({items: st.aiItems.map(({kind, id}) => ({kind, id})), date_range_days: +$('ai-range').value || null});
  $('ai-preview').addEventListener('click', () => safe(async () => {
    const r = await post('/v3/ai/preview', aiBody());
    st.aiPackages = r;
    $('ai-summary').innerHTML = r.packages.map(p => `<div class="report-meta"><p><strong>${esc(p.athlete.name)}</strong> · ${p.reports.length} report(s) · ${p.counts.deviations} deviation(s) · ${p.counts.within_range} within range · ${p.counts.descriptive} descriptive</p>
      <p>${p.sections.filter(s => s.pipeline_id !== 'P10').map(s => `<span class="status ${s.reports.length ? (s.deviations.length ? 'fail' : 'ready') : ''}">${esc(s.pipeline_id)} ${s.reports.length ? s.deviations.length + ' dev.' : 'no data'}</span>`).join(' ')}</p>
      ${p.excluded.length ? `<p class="helper">Excluded: ${p.excluded.map(e => esc(e.reason)).join('; ')}</p>` : ''}</div>`).join('');
    $('ai-json').textContent = JSON.stringify(r.packages, null, 2); $('ai-json').hidden = false;
    renderAISelection();
  }));
  $('ai-download').addEventListener('click', () => {
    if (!st.aiPackages) return;
    const blob = new Blob([JSON.stringify(st.aiPackages.packages, null, 2)], {type: 'application/json'});
    const url = URL.createObjectURL(blob), a = document.createElement('a'); a.href = url; a.download = 'atlas-evidence-package.json'; a.click(); setTimeout(() => URL.revokeObjectURL(url), 1000);
  });
  $('ai-process').addEventListener('click', () => safe(async () => {
    $('ai-process').disabled = true;
    const r = await post('/v3/ai/jobs', aiBody());
    $('ai-progress').innerHTML = `<p class="helper">Processing ${r.athletes} athlete(s) independently…</p>`;
    for (;;) {
      const j = await api('/v3/ai/jobs/' + r.id);
      if (!['queued', 'running'].includes(j.status)) {
        const kids = j.result?.children || [];
        $('ai-progress').innerHTML = `<div class="report-meta"><p>AI run ${badge(j.status)}${j.error ? ' · ' + esc(j.error) : ''}</p><ul>${kids.map(c => `<li>${esc(c.athlete_name)}: ${badge(c.status)} ${c.report_id ? `<a href="/api/v3/reports/${esc(c.report_id)}/html" target="_blank" rel="noopener">Open P10 report</a>` : esc(c.error || '')}${c.numeric_warnings?.length ? ` <span class="warning-text">Numbers not in evidence: ${esc(c.numeric_warnings.join(', '))}</span>` : ''}</li>`).join('')}</ul><p class="helper">The AI report is filed under P10 in Reports.</p></div>`;
        const newest = kids.find(c => c.report_id)?.report_id;
        st.reports = await api('/v3/reports'); renderAIReports(newest);
        break;
      }
      await new Promise(res => setTimeout(res, 1500));
    }
    renderAISelection();
  }));

  window.Atlas = {showEEG};
  // Start on the Atlas unless an EEG workspace hash was requested (app.js handles those).
  const start = location.hash.slice(1);
  if (!EEG_TABS.includes(start)) safe(async () => { await loadPipelines(); route(); });
  else showEEG();
})();
