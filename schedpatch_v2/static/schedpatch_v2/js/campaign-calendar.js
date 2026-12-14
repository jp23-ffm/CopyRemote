/**
 * Patching campaigns calendar (schedpatch_v2).
 * - Collapsible panel under the table: one row per patching scope, one column per day.
 * - Click on a marked day: popup with the waves of that day (copy / close).
 * - Campaign admins: modal to create, edit and delete campaigns and their waves.
 */
(function () {
    'use strict';

    const panel = document.getElementById('spcPanel');
    if (!panel) return;

    const OPTIONS = JSON.parse(document.getElementById('spc-options').textContent);
    const SCOPES = OPTIONS.scopes || [];
    const CRITERIA = OPTIONS.criteria || [];
    const YEARS = OPTIONS.years || [];
    const CAL = OPTIONS.calendar || {};
    const scopeByKey = Object.fromEntries(SCOPES.map(s => [s.key, s]));
    const canEdit = panel.dataset.canEdit === 'true';

    const STORAGE_KEY = 'schedpatch_v2_calendarOpen';
    const WEEKDAYS = ['Su', 'Mo', 'Tu', 'We', 'Th', 'Fr', 'Sa'];
    const DAY_NAMES = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'];

    const table = document.getElementById('spcTable');
    const scroll = document.getElementById('spcScroll');
    const popup = document.getElementById('spcPopup');

    let monthOffset = 0;   // navigation, in months from the default range
    let events = [];
    let loaded = false;
    let popupShownAt = 0;
    let popupCell = null;  // "scope|date" of the cell whose popup is open

    /* ---------------- Helpers ---------------- */

    const pad = n => String(n).padStart(2, '0');
    const iso = d => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
    const parseIso = s => { const [y, m, d] = s.split('-').map(Number); return new Date(y, m - 1, d); };
    const monthName = d => d.toLocaleString('en-US', {month: 'long'});
    const longDate = s => parseIso(s).toLocaleDateString('en-US', {weekday: 'short', day: 'numeric', month: 'short', year: 'numeric'});

    function esc(value) {
        return String(value ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
    }

    function csrfToken() {
        const input = document.querySelector('#spcModal [name=csrfmiddlewaretoken]');
        return input ? input.value : '';
    }

    async function fetchJson(url, options = {}) {
        const response = await fetch(url, options);
        let data = {};
        try { data = await response.json(); } catch (e) { /* non-JSON error page */ }
        if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
        return data;
    }

    /* ---------------- Panel (collapse + table height) ---------------- */

    function isOpen() {
        return !panel.classList.contains('collapsed');
    }

    function adjustTableHeight() {
        // inventory.css sizes the table to the viewport: give the panel its room
        const container = document.querySelector('.table-container');
        if (!container) return;
        const wrap = document.getElementById('spcWrap');
        const style = getComputedStyle(wrap);
        const used = wrap.offsetHeight + parseFloat(style.marginTop) + parseFloat(style.marginBottom);
        container.style.height = `max(180px, calc(100vh - 250px - ${Math.round(used)}px))`;
    }

    function setOpen(open) {
        panel.classList.toggle('collapsed', !open);
        document.getElementById('spcToggle').classList.toggle('collapsed', !open);
        document.getElementById('spcWrap').classList.toggle('collapsed', !open);
        localStorage.setItem(STORAGE_KEY, open);
        if (open && !loaded) loadCalendar();
        adjustTableHeight();
    }

    document.getElementById('spcToggle').addEventListener('click', () => setOpen(!isOpen()));
    window.addEventListener('resize', adjustTableHeight);

    /* ---------------- Calendar ---------------- */

    function currentRange() {
        const now = new Date();
        const before = CAL.months_before ?? 1;
        const after = CAL.months_after ?? 3;
        const start = new Date(now.getFullYear(), now.getMonth() - before + monthOffset, 1);
        const end = new Date(now.getFullYear(), now.getMonth() + after + monthOffset + 1, 0);
        return {start, end};
    }

    async function loadCalendar() {
        loaded = true;
        const {start, end} = currentRange();
        document.getElementById('spcRange').textContent =
            `${monthName(start)} ${start.getFullYear()} - ${monthName(end)} ${end.getFullYear()}`;
        try {
            const data = await fetchJson(`${panel.dataset.calendarUrl}?start=${iso(start)}&end=${iso(end)}`);
            events = data.events || [];
        } catch (e) {
            console.error('[Campaigns] calendar load failed:', e);
            events = [];
        }
        renderCalendar(start, end);
    }

    function dayClass(d, todayIso) {
        const classes = [];
        if (d.getDay() === 0 || d.getDay() === 6) classes.push('spc-weekend');
        if (iso(d) === todayIso) classes.push('spc-today');
        if (d.getDate() === 1) classes.push('spc-month-start');
        return classes.join(' ');
    }

    function renderCalendar(start, end) {
        hidePopup();
        const days = [];
        for (let d = new Date(start); d <= end; d.setDate(d.getDate() + 1)) days.push(new Date(d));
        const todayIso = iso(new Date());

        const byCell = {};
        events.forEach(e => (byCell[`${e.scope}|${e.date}`] ||= []).push(e));

        let months = '';
        for (let i = 0; i < days.length;) {
            const m = days[i].getMonth();
            let n = 0;
            while (i + n < days.length && days[i + n].getMonth() === m) n++;
            months += `<th class="spc-month" colspan="${n}">${monthName(days[i])} ${days[i].getFullYear()}</th>`;
            i += n;
        }
        const nums = days.map(d => `<th class="${dayClass(d, todayIso)}">${d.getDate()}</th>`).join('');
        const wds = days.map(d => `<th class="spc-wd ${dayClass(d, todayIso)}">${WEEKDAYS[d.getDay()]}</th>`).join('');

        let body = '';
        SCOPES.forEach(scope => {
            body += `<tr><td class="spc-scope" style="border-left-color: ${esc(scope.color)};" title="${esc(scope.imposed)}">${esc(scope.label)}</td>`;
            days.forEach(d => {
                const key = iso(d);
                const list = byCell[`${scope.key}|${key}`];
                let inner = '';
                if (list) {
                    const tip = list.map(e => `${e.campaign} / ${e.wave}`).join('\n');
                    inner = `<div class="spc-cell-mark" style="background: ${esc(scope.color)};" data-scope="${esc(scope.key)}" data-date="${key}" title="${esc(tip)}">${list.length > 1 ? list.length : ''}</div>`;
                }
                body += `<td class="${dayClass(d, todayIso)}">${inner}</td>`;
            });
            body += '</tr>';
        });

        table.innerHTML = `<thead><tr><th class="spc-scope" rowspan="3">Scope</th>${months}</tr><tr>${nums}</tr><tr>${wds}</tr></thead><tbody>${body}</tbody>`;

        // Show today near the left edge (a few days of history stay visible)
        const todayTh = table.querySelector('thead tr:nth-child(2) th.spc-today');
        scroll.scrollLeft = todayTh ? Math.max(0, todayTh.offsetLeft - 150 - 24 * 3) : 0;
        adjustTableHeight();
    }

    document.getElementById('spcPrev').addEventListener('click', () => { monthOffset--; loadCalendar(); });
    document.getElementById('spcNext').addEventListener('click', () => { monthOffset++; loadCalendar(); });
    document.getElementById('spcToday').addEventListener('click', () => { monthOffset = 0; loadCalendar(); });

    /* ---------------- Details popup ---------------- */

    function popupText(list, scope) {
        return list.map(e => {
            const lines = [
                `Campaign: ${e.campaign}`,
                `Wave: ${e.wave}`,
                `Date: ${longDate(e.date)} (${e.periodicity})`,
                `Scope: ${scope ? scope.label : e.scope}`,
            ];
            if (e.change_number) lines.push(`Change: ${e.change_number}`);
            Object.entries(e.criteria || {}).forEach(([k, v]) => lines.push(`${k}: ${v.join(', ')}`));
            return lines.join('\n');
        }).join('\n\n');
    }

    function showPopup(mark) {
        const scope = scopeByKey[mark.dataset.scope];
        const list = events.filter(e => e.scope === mark.dataset.scope && e.date === mark.dataset.date);
        if (!list.length) return;

        const rows = (label, value) => `<div class="spc-popup-row"><span class="spc-popup-label">${label}</span><span>${esc(value)}</span></div>`;
        const items = list.map(e => {
            let html = '<div class="spc-popup-item">';
            html += rows('Campaign', e.campaign);
            html += rows('Wave', e.wave);
            html += rows('Periodicity', e.periodicity);
            if (e.change_number) html += rows('Change', e.change_number);
            Object.entries(e.criteria || {}).forEach(([k, v]) => { html += rows(esc(k), v.join(', ')); });
            return html + '</div>';
        }).join('');

        popup.innerHTML = `
            <div class="spc-popup-head">
                <strong>${esc(scope ? scope.label : mark.dataset.scope)} - ${esc(longDate(mark.dataset.date))}</strong>
                <span class="spc-popup-actions">
                    <button type="button" class="spc-btn-light" data-action="copy">Copy</button>
                    <button type="button" class="spc-popup-close" data-action="close" title="Close">&times;</button>
                </span>
            </div>${items}`;
        popup.querySelector('[data-action="close"]').addEventListener('click', hidePopup);
        popup.querySelector('[data-action="copy"]').addEventListener('click', ev => {
            const btn = ev.currentTarget;
            navigator.clipboard.writeText(popupText(list, scope)).then(() => {
                btn.textContent = 'Copied';
                setTimeout(() => { btn.textContent = 'Copy'; }, 1500);
            }).catch(() => { btn.textContent = 'Copy failed'; });
        });

        // Above the cell (the calendar sits at the bottom of the page), below if there is no room
        popupShownAt = Date.now();
        popupCell = `${mark.dataset.scope}|${mark.dataset.date}`;
        popup.style.display = 'block';
        const rect = mark.getBoundingClientRect();
        const left = Math.min(Math.max(8, rect.left - 20), window.innerWidth - popup.offsetWidth - 8);
        let top = rect.top - popup.offsetHeight - 8;
        if (top < 8) top = rect.bottom + 8;
        popup.style.left = `${left}px`;
        popup.style.top = `${top}px`;
    }

    function hidePopup() {
        popup.style.display = 'none';
        popupCell = null;
    }

    table.addEventListener('click', ev => {
        const mark = ev.target.closest('.spc-cell-mark');
        if (mark) {
            ev.stopPropagation();
            // Second click on the same cell closes its popup
            if (popupCell === `${mark.dataset.scope}|${mark.dataset.date}`) hidePopup();
            else showPopup(mark);
        }
    });
    document.addEventListener('click', ev => {
        if (popup.style.display === 'block' && !popup.contains(ev.target)) hidePopup();
    });
    // A scroll event can arrive right after the click that opened the popup (smooth / inertial scroll): ignore it
    scroll.addEventListener('scroll', () => { if (Date.now() - popupShownAt > 400) hidePopup(); });

    /* ---------------- Edition modal (campaign admins) ---------------- */

    const modal = document.getElementById('spcModal');
    const blocksDiv = document.getElementById('spcBlocks');
    const errorSpan = document.getElementById('spcError');
    let campaignsById = {};

    function openModal() {
        errorSpan.textContent = '';
        modal.style.display = 'block';
        if (!blocksDiv.children.length) addBlock();
        loadList();
    }

    function closeModal() {
        modal.style.display = 'none';
        blocksDiv.innerHTML = '';
        errorSpan.textContent = '';
    }

    async function loadList() {
        const listDiv = document.getElementById('spcList');
        try {
            const data = await fetchJson(panel.dataset.listUrl);
            campaignsById = Object.fromEntries(data.campaigns.map(c => [c.id, c]));
            if (!data.campaigns.length) {
                listDiv.innerHTML = '<div class="spc-empty-msg">No campaign yet.</div>';
                return;
            }
            const rows = data.campaigns.map(c => {
                const scope = scopeByKey[c.scope];
                const waves = c.waves.map(w => w.periodicity === 'weekly'
                    ? `${esc(w.name)} (weekly from ${esc(w.start_date)}, ${w.nb_dates} dates)`
                    : `${esc(w.name)} (${esc(w.start_date)})`).join('<br>');
                return `<tr>
                    <td><span class="spc-chip" style="background: ${esc(scope ? scope.color : '#888')};"></span> ${esc(scope ? scope.label : c.scope)}</td>
                    <td>${esc(c.name)}</td>
                    <td>${waves}</td>
                    <td>${esc(c.change_number)}</td>
                    <td>${esc(c.updated_at)}${c.updated_by ? ' - ' + esc(c.updated_by) : ''}</td>
                    <td class="spc-list-actions">
                        <button type="button" class="spc-link-btn" data-edit="${c.id}">Edit</button>
                        <button type="button" class="spc-link-btn danger" data-delete="${c.id}">Delete</button>
                    </td></tr>`;
            }).join('');
            listDiv.innerHTML = `<table class="spc-list"><thead><tr><th>Scope</th><th>Campaign</th><th>Waves</th><th>Change</th><th>Last update</th><th></th></tr></thead><tbody>${rows}</tbody></table>`;
        } catch (e) {
            listDiv.innerHTML = `<div class="spc-error">Could not load the campaigns: ${esc(e.message)}</div>`;
        }
    }

    function waveHint(row) {
        const hint = row.querySelector('[data-w="hint"]');
        const periodicity = row.querySelector('[data-w="periodicity"]').value;
        const date = row.querySelector('[data-w="date"]').value;
        row.querySelector('[data-w="year-field"]').style.visibility = periodicity === 'weekly' ? 'visible' : 'hidden';
        if (!periodicity || !/^\d{4}-\d{2}-\d{2}$/.test(date)) {
            hint.textContent = '';
            return;
        }
        if (periodicity === 'specific') {
            hint.textContent = `Runs on ${longDate(date)}.`;
            return;
        }
        const year = parseInt(row.querySelector('[data-w="year"]').value, 10);
        const start = parseIso(date);
        const end = new Date(year, 11, 31);
        const count = start > end ? 0 : Math.floor((end - start) / (7 * 86400000)) + 1;
        hint.textContent = count
            ? `Every ${DAY_NAMES[start.getDay()]} from ${longDate(date)} to Dec 31, ${year}: ${count} date(s).`
            : 'The start date is after the end of the selected year.';
    }

    function addWave(block, wave = null) {
        const row = document.createElement('div');
        row.className = 'spc-wave';
        const yearOptions = YEARS.map(y => `<option value="${y}">${y}</option>`).join('');
        row.innerHTML = `
            <label class="spc-field"><span>Wave name</span><input type="text" data-w="name" maxlength="255"></label>
            <label class="spc-field"><span>Periodicity</span>
                <select data-w="periodicity"><option value="">Select</option><option value="weekly">Weekly</option><option value="specific">Specific date</option></select></label>
            <label class="spc-field"><span>Wave start date</span><input type="text" data-w="date" placeholder="Select date" autocomplete="off"></label>
            <label class="spc-field" data-w="year-field"><span>Until end of</span><select data-w="year">${yearOptions}</select></label>
            <button type="button" class="spc-remove-btn" data-w="remove" title="Remove this wave">&times;</button>
            <div class="spc-hint spc-wave-hint" data-w="hint"></div>`;
        block.querySelector('[data-k="waves"]').appendChild(row);

        if (wave) {
            row.querySelector('[data-w="name"]').value = wave.name;
            row.querySelector('[data-w="periodicity"]').value = wave.periodicity;
            row.querySelector('[data-w="date"]').value = wave.start_date;
            const yearSelect = row.querySelector('[data-w="year"]');
            if (![...yearSelect.options].some(o => o.value === String(wave.year))) {
                yearSelect.insertAdjacentHTML('afterbegin', `<option value="${wave.year}">${wave.year}</option>`);
            }
            yearSelect.value = wave.year;
        }

        const dateInput = row.querySelector('[data-w="date"]');
        if (typeof flatpickr !== 'undefined') {
            flatpickr(dateInput, {
                dateFormat: 'Y-m-d',
                allowInput: true,
                onChange: (selected, dateStr) => {
                    // Default the year of a weekly wave to the year of its start date
                    const yearSelect = row.querySelector('[data-w="year"]');
                    if (dateStr && [...yearSelect.options].some(o => o.value === dateStr.slice(0, 4))) {
                        if (parseInt(yearSelect.value, 10) < parseInt(dateStr.slice(0, 4), 10)) yearSelect.value = dateStr.slice(0, 4);
                    }
                    waveHint(row);
                },
            });
        }
        row.addEventListener('input', () => waveHint(row));
        row.addEventListener('change', () => waveHint(row));
        row.querySelector('[data-w="remove"]').addEventListener('click', () => row.remove());
        waveHint(row);
    }

    function updateScope(block) {
        const scope = scopeByKey[block.querySelector('[data-k="scope"]').value];
        block.style.borderLeftColor = scope ? scope.color : '';
        block.querySelector('[data-k="imposed"]').textContent = scope && scope.imposed ? `Imposes ${scope.imposed}` : '';
    }

    function addBlock(campaign = null) {
        const block = document.createElement('div');
        block.className = 'spc-block';
        block.dataset.id = campaign ? campaign.id : '';

        const scopeOptions = SCOPES.map(s => `<option value="${esc(s.key)}">${esc(s.label)}</option>`).join('');
        const criteriaHtml = CRITERIA.map(c => `
            <div class="spc-field"><span>${esc(c.label)}</span>
                <div class="spc-checks" data-criteria="${esc(c.field)}">
                    ${c.values.map(v => `<label><input type="checkbox" value="${esc(v)}"> ${esc(v)}</label>`).join('')}
                </div>
                <small class="spc-hint">None checked = all</small>
            </div>`).join('');

        block.innerHTML = `
            <div class="spc-block-head">
                <span>${campaign ? 'Edit campaign: ' + esc(campaign.name) : 'New campaign'}</span>
                <button type="button" class="spc-remove-btn" data-k="remove" title="Remove from the form (nothing is deleted)">&times;</button>
            </div>
            <div class="spc-grid">
                <label class="spc-field"><span>Patching scope</span>
                    <select data-k="scope"><option value="">Select</option>${scopeOptions}</select>
                    <small class="spc-hint" data-k="imposed"></small></label>
                ${criteriaHtml}
                <label class="spc-field wide"><span>Campaign name</span><input type="text" data-k="name" maxlength="255"></label>
                <label class="spc-field"><span>SNOW change</span><input type="text" data-k="change" maxlength="50" placeholder="CHG..."></label>
            </div>
            <div data-k="waves"></div>
            <button type="button" class="spc-add-btn" data-k="add-wave">Add wave +</button>`;
        blocksDiv.appendChild(block);

        const scopeSelect = block.querySelector('[data-k="scope"]');
        scopeSelect.addEventListener('change', () => updateScope(block));
        block.querySelector('[data-k="remove"]').addEventListener('click', () => block.remove());
        block.querySelector('[data-k="add-wave"]').addEventListener('click', () => addWave(block));

        if (campaign) {
            scopeSelect.value = campaign.scope;
            block.querySelector('[data-k="name"]').value = campaign.name;
            block.querySelector('[data-k="change"]').value = campaign.change_number;
            Object.entries(campaign.criteria || {}).forEach(([field, values]) => {
                block.querySelectorAll(`[data-criteria="${field}"] input`).forEach(cb => { cb.checked = values.includes(cb.value); });
            });
            campaign.waves.forEach(w => addWave(block, w));
        } else {
            addWave(block);
        }
        updateScope(block);
        block.scrollIntoView({behavior: 'smooth', block: 'nearest'});
        return block;
    }

    function collect() {
        return [...blocksDiv.querySelectorAll('.spc-block')].map(block => {
            const criteria = {};
            block.querySelectorAll('[data-criteria]').forEach(box => {
                criteria[box.dataset.criteria] = [...box.querySelectorAll('input:checked')].map(cb => cb.value);
            });
            return {
                id: block.dataset.id ? parseInt(block.dataset.id, 10) : null,
                scope: block.querySelector('[data-k="scope"]').value,
                name: block.querySelector('[data-k="name"]').value,
                change_number: block.querySelector('[data-k="change"]').value,
                criteria,
                waves: [...block.querySelectorAll('.spc-wave')].map(row => ({
                    name: row.querySelector('[data-w="name"]').value,
                    periodicity: row.querySelector('[data-w="periodicity"]').value,
                    start_date: row.querySelector('[data-w="date"]').value,
                    year: row.querySelector('[data-w="year"]').value,
                })),
            };
        });
    }

    async function submit() {
        errorSpan.textContent = '';
        const campaigns = collect();
        if (!campaigns.length) {
            errorSpan.textContent = 'Nothing to save: add a campaign first.';
            return;
        }
        const btn = document.getElementById('spcSubmit');
        btn.disabled = true;
        try {
            await fetchJson(panel.dataset.saveUrl, {
                method: 'POST',
                headers: {'Content-Type': 'application/json', 'X-CSRFToken': csrfToken()},
                body: JSON.stringify({campaigns}),
            });
            closeModal();
            setOpen(true);
            loadCalendar();
        } catch (e) {
            errorSpan.textContent = e.message;
        } finally {
            btn.disabled = false;
        }
    }

    async function deleteCampaign(id) {
        const campaign = campaignsById[id];
        if (!confirm(`Delete the campaign "${campaign ? campaign.name : id}" and all its waves?`)) return;
        try {
            await fetchJson(panel.dataset.deleteUrl.replace('/0/', `/${id}/`), {
                method: 'POST',
                headers: {'X-CSRFToken': csrfToken()},
            });
            const block = blocksDiv.querySelector(`.spc-block[data-id="${id}"]`);
            if (block) block.remove();
            loadList();
            loadCalendar();
        } catch (e) {
            errorSpan.textContent = e.message;
        }
    }

    if (canEdit && modal) {
        document.getElementById('spcEditBtn').addEventListener('click', openModal);
        document.getElementById('spcModalClose').addEventListener('click', closeModal);
        document.getElementById('spcCancel').addEventListener('click', closeModal);
        document.getElementById('spcAddCampaign').addEventListener('click', () => addBlock());
        document.getElementById('spcSubmit').addEventListener('click', submit);
        document.getElementById('spcList').addEventListener('click', ev => {
            const edit = ev.target.closest('[data-edit]');
            const del = ev.target.closest('[data-delete]');
            if (edit) {
                const id = edit.dataset.edit;
                const existing = blocksDiv.querySelector(`.spc-block[data-id="${id}"]`);
                if (existing) existing.scrollIntoView({behavior: 'smooth', block: 'nearest'});
                else if (campaignsById[id]) addBlock(campaignsById[id]);
            } else if (del) {
                deleteCampaign(del.dataset.delete);
            }
        });
        document.addEventListener('keydown', ev => {
            if (ev.key === 'Escape' && modal.style.display === 'block' && !document.querySelector('.flatpickr-calendar.open')) closeModal();
        });
    }
    document.addEventListener('keydown', ev => { if (ev.key === 'Escape') hidePopup(); });

    /* ---------------- Init ---------------- */

    setOpen(localStorage.getItem(STORAGE_KEY) === 'true');
})();
