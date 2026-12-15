let currentHostname = null;
let pendingReload = false;
let addFormVisible = true;
let historyVisible = false;
let editingEntryId = null;  // id of the entry loaded in the form for editing, null when adding

// focus: 'open' | 'obso' | 'obso_passed' | 'resolved' when opened from a badge of the annotation column
function editAnnotation(hostname, focus = null) {
    currentHostname = hostname;
    pendingReload = false;
    historyFilter = HISTORY_FILTERS.some(f => f.key === focus) ? focus : 'all';

    document.getElementById('annotationModal').style.display = 'flex';
    document.getElementById('annotation-hostname-display').textContent = hostname;
    document.getElementById('modal-hostname').value = hostname;

    _resetAddForm();

    const summaryLink = document.getElementById('annotation-summary-link');
    if (summaryLink) summaryLink.href = summaryLink.dataset.base + '?server=' + encodeURIComponent('@' + hostname);

    fetch(`/inventory/annotation/${encodeURIComponent(hostname)}/`)
        .then(r => r.json())
        .then(data => {
            const history = data.history || [];
            displayHistory(history);
            _applyInitialLayout(Boolean(focus));
        })
        .catch(() => alert('Error loading annotations'));
}

// showHistory: opened from a badge (history first); from the pencil, the add form comes first
function _applyInitialLayout(showHistory) {
    const addForm = document.getElementById('annotation-add-form');
    const toggleBtn = document.getElementById('toggle-add-btn');
    const historySection = document.getElementById('history-section');
    const historyBtn = document.getElementById('history-toggle-btn');

    addFormVisible = !showHistory;
    historyVisible = showHistory;

    if (addForm) addForm.style.display = addFormVisible ? 'block' : 'none';
    if (toggleBtn) toggleBtn.innerHTML = addFormVisible ? '&#9660; Hide' : '&#9654; Show';
    if (historySection) historySection.style.display = historyVisible ? 'block' : 'none';
    if (historyBtn) historyBtn.innerHTML = historyVisible ? '&#9660; Hide annotations' : '&#9654; Show annotations';
}

function saveAnnotation() {
    if (!currentHostname) return;

    const notes = document.getElementById('annotation-notes').value.trim();
    const type = document.getElementById('annotation-type').value;
    const servicenow = document.getElementById('annotation-servicenow').value.trim();

    if (!_annotationFormIsValid()) return;

    const finalType = type;
    const params = new URLSearchParams({action: editingEntryId ? 'edit' : 'add', notes, type: finalType, servicenow});
    if (editingEntryId) {
        params.append('entry_id', editingEntryId);
        const resolutionNote = document.getElementById('annotation-resolution-note');
        if (resolutionNote) params.append('resolution_note', resolutionNote.value.trim());
    }

    if (finalType === 'OBSO') {
        const obso = {
            category: document.getElementById('obso-category').value,
            product: document.getElementById('obso-product').value.trim(),
            version: document.getElementById('obso-version').value.trim(),
            eol_date: document.getElementById('obso-eol-date').value,
            target: document.getElementById('obso-target').value.trim(),
        };
        Object.entries(obso).forEach(([k, v]) => params.append('obso_' + k, v));
    }

    const btn = document.getElementById('annotation-save-btn');
    btn.disabled = true;
    btn.textContent = 'Saving...';

    fetch(`/inventory/annotation/${encodeURIComponent(currentHostname)}/`, {
        method: 'POST',
        headers: {'Content-Type': 'application/x-www-form-urlencoded', 'X-CSRFToken': getCsrfToken()},
        body: params
    })
    .then(r => r.json())
    .then(data => {
        if (data.success) {
            pendingReload = true;
            closeAnnotationModal();  // reloads the table, keeping the horizontal scroll
        } else {
            alert('Error: ' + data.message);
        }
    })
    .catch(() => alert('Connection error'))
    .finally(() => {
        btn.textContent = 'Save';
        updateAnnotationSaveState();
    });
}

// Save is enabled once a type is chosen and the text is filled (for OBSO: the product, the text being optional)
function _annotationFormIsValid() {
    const type = document.getElementById('annotation-type').value;
    if (!type) return false;
    if (type === 'OBSO') return document.getElementById('obso-product').value.trim() !== '';
    return document.getElementById('annotation-notes').value.trim() !== '';
}

function updateAnnotationSaveState() {
    const btn = document.getElementById('annotation-save-btn');
    if (!btn) return;
    btn.disabled = !_annotationFormIsValid();
    btn.title = btn.disabled ? 'Choose a type and fill the annotation (the product for OBSO)' : '';
}

// Load an existing entry in the form; Save then updates it instead of adding a new one
function startEditEntry(entryId) {
    const entry = lastHistory.find(e => String(e.id) === String(entryId));
    if (!entry) return;

    _clearAddForm();
    editingEntryId = entry.id;

    const typeSelect = document.getElementById('annotation-type');
    typeSelect.value = entry.type || '';
    if (typeSelect.value !== (entry.type || '')) typeSelect.value = 'OTHER';  // legacy type not in the list
    document.getElementById('annotation-servicenow').value = entry.servicenow || '';
    // The auto OBSO label is rebuilt on save: leave the text empty so it follows the edited details
    document.getElementById('annotation-notes').value = entry.text_is_auto ? '' : (entry.text || '');

    const obso = entry.obso || {};
    const obsoValues = {'obso-category': obso.category, 'obso-product': obso.product, 'obso-version': obso.version,
                        'obso-eol-date': obso.eol_date, 'obso-target': obso.target};
    Object.entries(obsoValues).forEach(([id, v]) => {
        if (id === 'obso-eol-date') _setDateInput(document.getElementById(id), v);
        else document.getElementById(id).value = v || '';
    });
    if (typeof toggleObsoFields === 'function') toggleObsoFields();

    const resolutionGroup = document.getElementById('annotation-resolution-group');
    if (resolutionGroup) {
        resolutionGroup.style.display = _isOpen(entry) ? 'none' : 'block';
        document.getElementById('annotation-resolution-note').value = entry.resolution_note || '';
    }
    document.getElementById('annotation-form-title').textContent = 'Edit annotation';
    document.getElementById('annotation-cancel-edit').style.display = '';

    const addForm = document.getElementById('annotation-add-form');
    addFormVisible = true;
    addForm.style.display = 'block';
    document.getElementById('toggle-add-btn').innerHTML = '&#9660; Hide';
    addForm.scrollIntoView({behavior: 'smooth', block: 'start'});
    updateAnnotationSaveState();
}

function cancelAnnotationEdit() {
    _clearAddForm();
}

function closeAnnotationModal() {
    document.getElementById('annotationModal').style.display = 'none';
    currentHostname = null;
    _resetAddForm();
    if (pendingReload) {
        pendingReload = false;
        reloadKeepingScroll();
    }
}

// The table scrolls inside .table-container and browsers do not restore that scroll on reload.
// Its position is remembered while scrolling and restored when the same page is loaded again
// (F5, modal close, bulk edit, pagination, sort, filters), including while lazy columns widen the table.
const SCROLL_KEY = 'inventoryScrollLeft:' + window.location.pathname;
let _scrollTarget = null;  // position to restore, dropped as soon as the user scrolls

function _tableContainer() {
    return document.querySelector('.table-container');
}

function _saveScroll() {
    const container = _tableContainer();
    if (container) sessionStorage.setItem(SCROLL_KEY, String(container.scrollLeft));
}

function reloadKeepingScroll() {
    _saveScroll();
    window.location.reload();
}

function _isSamePageNavigation() {
    const nav = performance.getEntriesByType('navigation')[0];
    if (nav && nav.type === 'reload') return true;
    try {
        return Boolean(document.referrer) && new URL(document.referrer).pathname === window.location.pathname;
    } catch (e) {
        return false;
    }
}

function _applyScrollTarget() {
    const container = _tableContainer();
    if (container && _scrollTarget !== null) container.scrollLeft = _scrollTarget;
}

document.addEventListener('DOMContentLoaded', () => {
    const container = _tableContainer();
    if (!container) return;

    const saved = sessionStorage.getItem(SCROLL_KEY);
    if (saved !== null && _isSamePageNavigation()) {
        _scrollTarget = parseInt(saved, 10) || 0;
        _applyScrollTarget();

        // Lazy-loaded columns widen the table after load: re-apply until the user scrolls (max 5 s)
        const table = container.querySelector('table');
        if (table && window.ResizeObserver) {
            const observer = new ResizeObserver(_applyScrollTarget);
            observer.observe(table);
            setTimeout(() => { observer.disconnect(); _scrollTarget = null; }, 5000);
        }
        ['wheel', 'mousedown', 'touchstart', 'keydown'].forEach(evt =>
            container.addEventListener(evt, () => { _scrollTarget = null; }, {once: true, passive: true}));
    }

    let timer = null;
    container.addEventListener('scroll', () => {
        clearTimeout(timer);
        timer = setTimeout(_saveScroll, 150);
    }, {passive: true});
    window.addEventListener('pagehide', _saveScroll);
});
window.addEventListener('load', _applyScrollTarget);

function toggleAddForm() {
    const form = document.getElementById('annotation-add-form');
    const btn = document.getElementById('toggle-add-btn');
    addFormVisible = !addFormVisible;
    form.style.display = addFormVisible ? 'block' : 'none';
    btn.innerHTML = addFormVisible ? '&#9660; Hide' : '&#9654; Show';
}

function toggleHistory() {
    const section = document.getElementById('history-section');
    const btn = document.getElementById('history-toggle-btn');
    historyVisible = !historyVisible;
    section.style.display = historyVisible ? 'block' : 'none';
    btn.innerHTML = historyVisible ? '&#9660; Hide annotations' : '&#9654; Show annotations';
}

// Same groups as the badges of the annotation column
const HISTORY_FILTERS = [
    {key: 'all', label: 'All', match: () => true},
    {key: 'open', label: 'Open', match: e => _isOpen(e) && e.type !== 'OBSO'},
    {key: 'obso_passed', label: 'OBSO EOL passed', match: e => _isOpen(e) && _isEolPassed(e)},
    {key: 'obso', label: 'OBSO', match: e => _isOpen(e) && e.type === 'OBSO' && !_isEolPassed(e)},
    {key: 'resolved', label: 'Resolved', match: e => !_isOpen(e)},
];
let historyFilter = 'all';
let lastHistory = [];

function _isOpen(entry) {
    return (entry.status || 'open') === 'open';
}

function _isEolPassed(entry) {
    const eol = entry.type === 'OBSO' && entry.obso ? entry.obso.eol_date : '';
    return Boolean(eol) && eol < new Date().toISOString().slice(0, 10);
}

// Open OBSO first (end of support passed on top), then other open entries, then resolved; most recent first in each group
function _historyRank(entry) {
    if (!_isOpen(entry)) return 3;
    if (entry.type !== 'OBSO') return 2;
    return _isEolPassed(entry) ? 0 : 1;
}

function setHistoryFilter(key) {
    historyFilter = key;
    displayHistory(lastHistory);
}

function _renderHistoryFilters(history) {
    let bar = document.getElementById('annotation-history-filters');
    if (!bar) {
        bar = document.createElement('div');
        bar.id = 'annotation-history-filters';
        bar.className = 'history-filters';
        const list = document.getElementById('annotation-history');
        list.parentNode.insertBefore(bar, list);
    }
    bar.innerHTML = HISTORY_FILTERS.map(f => {
        const count = history.filter(f.match).length;
        if (f.key !== 'all' && count === 0 && historyFilter !== f.key) return '';
        return `<button type="button" class="history-filter hf-${f.key}${historyFilter === f.key ? ' active' : ''}" onclick="setHistoryFilter('${f.key}')">${f.label} <span>${count}</span></button>`;
    }).join('');
    bar.style.display = history.length ? 'flex' : 'none';
}

function displayHistory(history) {
    const container = document.getElementById('annotation-history');
    const emptyMsg = document.getElementById('no-annotations-msg');
    container.innerHTML = '';
    lastHistory = history || [];
    _renderHistoryFilters(lastHistory);

    if (lastHistory.length === 0) {
        if (emptyMsg) emptyMsg.style.display = 'block';
        return;
    }
    if (emptyMsg) emptyMsg.style.display = 'none';

    const filter = HISTORY_FILTERS.find(f => f.key === historyFilter) || HISTORY_FILTERS[0];
    const entries = lastHistory
        .filter(filter.match)
        .sort((a, b) => _historyRank(a) - _historyRank(b) || (b.date || '').localeCompare(a.date || ''));

    if (entries.length === 0) {
        container.innerHTML = '<div class="annotation-empty-msg">No annotation in this group.</div>';
        return;
    }

    entries.forEach(entry => {
        const isResolved = !_isOpen(entry);
        const isObso = entry.type === 'OBSO';

        const div = document.createElement('div');
        div.className = 'history-entry' + (isObso ? ' history-entry-obso' : '') + (isResolved ? ' history-entry-resolved' : '');

        const date = new Date(entry.date);
        const formattedDate = date.toLocaleDateString() + ' ' + date.toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'});

        const resolvedInfo = isResolved && entry.resolved_by
            ? ` by ${escapeHtml(entry.resolved_by)}${entry.resolved_at ? ' on ' + new Date(entry.resolved_at).toLocaleDateString() : ''}`
            : '';
        const typeClass = (entry.type || 'none').replace(/[^A-Za-z0-9_-]/g, '');
        const showText = entry.text && !(isObso && entry.text_is_auto);

        div.innerHTML = `
            <div class="history-meta">
                <span class="history-type-pill type-${typeClass}">${escapeHtml(entry.type || 'No type')}</span>
                <strong>${escapeHtml(entry.user || '')}</strong> &bull; ${formattedDate}
                ${isResolved ? `<span class="history-resolved-badge">Resolved${resolvedInfo}</span>` : ''}
                ${entry.id ? `<span class="history-actions">
                    <button class="annotation-resolve-btn" onclick="startEditEntry(${Number(entry.id)})">Edit</button>
                    <button class="annotation-resolve-btn" data-entry-id="${entry.id}" data-target-status="${isResolved ? 'reopen' : 'resolve'}" onclick="toggleEntryStatus(this)">
                        ${isResolved ? 'Reopen' : 'Resolve'}
                    </button>
                </span>` : ''}
            </div>
            ${isObso ? _obsoDetailsHtml(entry.obso) : ''}
            ${showText || entry.servicenow ? `<div class="history-text">
                ${entry.servicenow ? `<span class="annotation-ritm">${escapeHtml(entry.servicenow)}</span>` : ''}
                ${showText ? escapeHtml(entry.text) : ''}
            </div>` : ''}
            ${isResolved && entry.resolution_note ? `<div class="history-resolution-note"><span>Resolution:</span> ${escapeHtml(entry.resolution_note)}</div>` : ''}
            ${entry.edited_by ? `<div class="history-edited">Edited by ${escapeHtml(entry.edited_by)}${entry.edited_at ? ' on ' + new Date(entry.edited_at).toLocaleDateString() : ''}</div>` : ''}
        `;
        container.appendChild(div);
    });
}

// One labelled column per OBSO field, same layout as the summary page
function _obsoDetailsHtml(obso) {
    if (!obso) return '';
    const today = new Date().toISOString().slice(0, 10);
    const cell = (label, value, extraClass = '', valueClass = '') =>
        `<div class="obso-cell ${extraClass}"><span class="obso-k">${label}</span>`
        + `<span class="obso-v ${value ? valueClass : 'empty'}">${value || '&ndash;'}</span></div>`;

    const category = obso.category ? escapeHtml(obso.category === 'OS' ? 'OS' : obso.category.charAt(0) + obso.category.slice(1).toLowerCase()) : '';
    let eol = '';
    const passed = Boolean(obso.eol_date) && obso.eol_date < today;
    if (obso.eol_date) {
        const [y, m, d] = obso.eol_date.split('-');
        eol = `${d}.${m}.${y}` + (passed ? ' (passed)' : '');
    }
    return `<div class="obso-grid">
        ${cell('Category', category)}
        ${cell('Product', escapeHtml(obso.product || ''), 'obso-cell-product')}
        ${cell('Version', escapeHtml(obso.version || ''))}
        ${cell('End of support', eol, 'obso-cell-eol', passed ? 'eol-passed' : '')}
        ${cell('Target', escapeHtml(obso.target || ''), 'obso-cell-target')}
    </div>`;
}

// Set an input that may carry a flatpickr instance (keeps the calendar in sync)
function _setDateInput(el, value) {
    if (!el) return;
    if (el._flatpickr) {
        if (value) el._flatpickr.setDate(value, false); else el._flatpickr.clear();
    } else {
        el.value = value || '';
    }
}

function toggleEntryStatus(btn) {
    if (!currentHostname) return;
    if (btn.getAttribute('data-target-status') === 'resolve') {
        _showResolveBox(btn);
    } else {
        _sendEntryStatus(btn, 'reopen', '');
    }
}

// Inline box under the entry: optional comment, then Confirm / Cancel
function _showResolveBox(btn) {
    const entryDiv = btn.closest('.history-entry');
    if (entryDiv.querySelector('.resolve-box')) return;
    const box = document.createElement('div');
    box.className = 'resolve-box';
    box.innerHTML = `
        <textarea rows="2" placeholder="Resolution comment (optional)"></textarea>
        <div class="resolve-box-actions">
            <button type="button" class="annotation-resolve-btn resolve-cancel">Cancel</button>
            <button type="button" class="annotation-resolve-btn resolve-confirm">Confirm resolve</button>
        </div>`;
    entryDiv.appendChild(box);
    const textarea = box.querySelector('textarea');
    textarea.focus();
    box.querySelector('.resolve-cancel').onclick = () => box.remove();
    box.querySelector('.resolve-confirm').onclick = (e) => _sendEntryStatus(e.target, 'resolve', textarea.value.trim(), btn.getAttribute('data-entry-id'));
}

function _sendEntryStatus(btn, action, note, entryId = null) {
    entryId = entryId || btn.getAttribute('data-entry-id');
    btn.disabled = true;

    fetch(`/inventory/annotation/${encodeURIComponent(currentHostname)}/`, {
        method: 'POST',
        headers: {'Content-Type': 'application/x-www-form-urlencoded', 'X-CSRFToken': getCsrfToken()},
        body: new URLSearchParams({action, entry_id: entryId, note})
    })
    .then(r => r.json())
    .then(data => {
        if (data.success) {
            displayHistory(data.history || []);
            pendingReload = true;
        } else {
            alert('Error: ' + data.message);
            btn.disabled = false;
        }
    })
    .catch(() => {
        alert('Connection error');
        btn.disabled = false;
    });
}

function _resetAddForm() {
    _clearAddForm();

    // Ensure add form is visible, history collapsed
    const addForm = document.getElementById('annotation-add-form');
    const toggleBtn = document.getElementById('toggle-add-btn');
    const historySection = document.getElementById('history-section');
    const historyBtn = document.getElementById('history-toggle-btn');
    if (addForm) addForm.style.display = 'block';
    if (toggleBtn) toggleBtn.innerHTML = '&#9660; Hide';
    if (historySection) historySection.style.display = 'none';
    if (historyBtn) historyBtn.innerHTML = '&#9654; Show annotations';
    addFormVisible = true;
    historyVisible = false;
}

// Empty the form and leave the edit mode (layout untouched)
function _clearAddForm() {
    editingEntryId = null;
    const title = document.getElementById('annotation-form-title');
    if (title) title.textContent = 'Add annotation';
    const cancelEdit = document.getElementById('annotation-cancel-edit');
    if (cancelEdit) cancelEdit.style.display = 'none';
    const resolutionGroup = document.getElementById('annotation-resolution-group');
    if (resolutionGroup) resolutionGroup.style.display = 'none';
    const resolutionNote = document.getElementById('annotation-resolution-note');
    if (resolutionNote) resolutionNote.value = '';

    const typeSelect = document.getElementById('annotation-type');
    if (typeSelect) typeSelect.value = '';
    const servicenow = document.getElementById('annotation-servicenow');
    const notes = document.getElementById('annotation-notes');
    if (servicenow) servicenow.value = '';
    if (notes) notes.value = '';
    _setDateInput(document.getElementById('obso-eol-date'), '');
    ['obso-category', 'obso-product', 'obso-version', 'obso-target'].forEach(id => {
        const el = document.getElementById(id);
        if (el) el.value = '';
    });
    const obsoFields = document.getElementById('annotation-obso-fields');
    if (obsoFields) obsoFields.style.display = 'none';
    updateAnnotationSaveState();
}

function escapeHtml(text) {
    if (text === null || text === undefined) return '';
    const div = document.createElement('div');
    div.textContent = String(text);
    return div.innerHTML;
}

function getCsrfToken() {
    for (let cookie of document.cookie.split(';')) {
        const [name, value] = cookie.trim().split('=');
        if (name === 'csrftoken') return value;
    }
    const meta = document.querySelector('meta[name="csrf-token"]');
    return meta ? meta.getAttribute('content') : '';
}

document.addEventListener('click', function (event) {
    const modal = document.getElementById('annotationModal');
    if (event.target === modal) closeAnnotationModal();
});

document.addEventListener('keydown', function (event) {
    if (event.key === 'Escape') {
        const modal = document.getElementById('annotationModal');
        if (modal && modal.style.display === 'flex') closeAnnotationModal();
    }
});

// Annotation column display: status badges (default) or last annotation text, remembered per browser
const ANNOTATION_VIEW_KEY = 'inventoryAnnotationView';

function _applyAnnotationView(mode) {
    const table = document.getElementById('serversTable');
    if (table) table.classList.toggle('ann-view-mode-text', mode === 'text');
    document.querySelectorAll('.ann-view-toggle').forEach(btn => {
        btn.title = mode === 'text' ? 'Show status badges' : 'Show last annotation';
        btn.classList.toggle('active', mode === 'text');
        btn.setAttribute('aria-pressed', String(mode === 'text'));
    });
}

function toggleAnnotationView() {
    const mode = localStorage.getItem(ANNOTATION_VIEW_KEY) === 'text' ? 'badges' : 'text';
    localStorage.setItem(ANNOTATION_VIEW_KEY, mode);
    _applyAnnotationView(mode);
}

document.addEventListener('DOMContentLoaded', () => _applyAnnotationView(localStorage.getItem(ANNOTATION_VIEW_KEY)));
