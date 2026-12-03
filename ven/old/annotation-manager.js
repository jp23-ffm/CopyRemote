let currentHostname = null;
let pendingReload = false;
let addFormVisible = true;
let historyVisible = false;

function editAnnotation(hostname, openHistory = false) {
    currentHostname = hostname;
    pendingReload = false;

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
            _applyInitialLayout(history.length > 0 || openHistory);
        })
        .catch(() => alert('Error loading annotations'));
}

function _applyInitialLayout(hasAnnotations) {
    const addForm = document.getElementById('annotation-add-form');
    const toggleBtn = document.getElementById('toggle-add-btn');
    const historySection = document.getElementById('history-section');
    const historyBtn = document.getElementById('history-toggle-btn');

    addFormVisible = !hasAnnotations;
    historyVisible = hasAnnotations;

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

    const finalType = type;
    const params = new URLSearchParams({action: 'add', notes, type: finalType, servicenow});

    if (finalType === 'OBSO') {
        const obso = {
            category: document.getElementById('obso-category').value,
            product: document.getElementById('obso-product').value.trim(),
            version: document.getElementById('obso-version').value.trim(),
            eol_date: document.getElementById('obso-eol-date').value,
            target: document.getElementById('obso-target').value.trim(),
        };
        if (!obso.product) {
            alert('The product is required for an OBSO annotation.');
            return;
        }
        Object.entries(obso).forEach(([k, v]) => params.append('obso_' + k, v));
    } else if (!notes) {
        return;
    }

    const btn = document.querySelector('#annotation-add-form .btn-save');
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
            _resetAddForm();
            displayHistory(data.history || []);
            pendingReload = true;
        } else {
            alert('Error: ' + data.message);
        }
    })
    .catch(() => alert('Connection error'))
    .finally(() => {
        btn.disabled = false;
        btn.textContent = 'Save';
    });
}

function closeAnnotationModal() {
    document.getElementById('annotationModal').style.display = 'none';
    currentHostname = null;
    _resetAddForm();
    if (pendingReload) {
        pendingReload = false;
        window.location.reload();
    }
}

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

function displayHistory(history) {
    const container = document.getElementById('annotation-history');
    const emptyMsg = document.getElementById('no-annotations-msg');
    container.innerHTML = '';

    if (!history || history.length === 0) {
        if (emptyMsg) emptyMsg.style.display = 'block';
        return;
    }
    if (emptyMsg) emptyMsg.style.display = 'none';

    history.forEach(entry => {
        const status = entry.status || 'open';
        const isResolved = status === 'resolved';

        const div = document.createElement('div');
        div.className = 'history-entry' + (isResolved ? ' history-entry-resolved' : '');

        const date = new Date(entry.date);
        const formattedDate = date.toLocaleDateString() + ' ' + date.toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'});

        const resolvedInfo = isResolved && entry.resolved_by
            ? ` by ${escapeHtml(entry.resolved_by)}${entry.resolved_at ? ' on ' + new Date(entry.resolved_at).toLocaleDateString() : ''}`
            : '';

        div.innerHTML = `
            <div class="history-meta">
                <strong>${escapeHtml(entry.user || '')}</strong> &bull; ${formattedDate}
                ${isResolved ? `<span class="history-resolved-badge">Resolved${resolvedInfo}</span>` : ''}
                ${entry.id ? `<button class="annotation-resolve-btn" data-entry-id="${entry.id}" data-target-status="${isResolved ? 'reopen' : 'resolve'}" onclick="toggleEntryStatus(this)">
                    ${isResolved ? 'Reopen' : 'Resolve'}
                </button>` : ''}
            </div>
            <div class="history-text">
                <strong>[${escapeHtml(entry.type || 'N/A')}]</strong>
                ${entry.servicenow ? `<span class="annotation-ritm">${escapeHtml(entry.servicenow)}</span>` : ''}
                ${escapeHtml(entry.text || '')}
            </div>
            ${_obsoDetailsHtml(entry.obso)}
        `;
        container.appendChild(div);
    });
}

function _obsoDetailsHtml(obso) {
    if (!obso) return '';
    const today = new Date().toISOString().slice(0, 10);
    const parts = [];
    if (obso.category) parts.push(escapeHtml(obso.category));
    if (obso.product) parts.push('<strong>' + escapeHtml(obso.product) + (obso.version ? ' ' + escapeHtml(obso.version) : '') + '</strong>');
    if (obso.eol_date) {
        const passed = obso.eol_date < today;
        parts.push(`<span class="${passed ? 'eol-passed' : ''}">End of support: ${escapeHtml(obso.eol_date)}${passed ? ' (passed)' : ''}</span>`);
    }
    if (obso.target) parts.push('Target: ' + escapeHtml(obso.target));
    return `<div class="annotation-obso-details">${parts.join(' &middot; ')}</div>`;
}

function toggleEntryStatus(btn) {
    if (!currentHostname) return;

    const entryId = btn.getAttribute('data-entry-id');
    const action = btn.getAttribute('data-target-status'); // 'resolve' or 'reopen'
    btn.disabled = true;

    fetch(`/inventory/annotation/${encodeURIComponent(currentHostname)}/`, {
        method: 'POST',
        headers: {'Content-Type': 'application/x-www-form-urlencoded', 'X-CSRFToken': getCsrfToken()},
        body: `action=${action}&entry_id=${encodeURIComponent(entryId)}`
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
    const typeSelect = document.getElementById('annotation-type');
    if (typeSelect) typeSelect.value = '';
    const servicenow = document.getElementById('annotation-servicenow');
    const notes = document.getElementById('annotation-notes');
    if (servicenow) servicenow.value = '';
    if (notes) notes.value = '';
    ['obso-category', 'obso-product', 'obso-version', 'obso-eol-date', 'obso-target'].forEach(id => {
        const el = document.getElementById(id);
        if (el) el.value = '';
    });
    const obsoFields = document.getElementById('annotation-obso-fields');
    if (obsoFields) obsoFields.style.display = 'none';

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
