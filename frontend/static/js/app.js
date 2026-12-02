"use strict";

const main = document.querySelector("#content");
const pages = {
    home: "发现", items: "馆藏", detail: "作品详情", search: "搜索",
    graph: "作品关联", performance: "性能报告", admin: "管理", auth: "账户",
    favorites: "收藏", ask: "问答", submissions: "作品投稿"
};
const types = { movie: "电影", book: "图书", music: "音乐", article: "文章", game: "游戏", other: "其他" };
const modes = { exact: "精确搜索", keyword: "关键词 FTS5", semantic: "语义 BGE", hybrid: "混合 RRF" };
const relations = { RELATED_TO: "相关", INSPIRED_BY: "灵感来自", ADAPTED_FROM: "改编自", REFERENCES: "引用", SIMILAR_TO: "相似" };
const queryParams = new URLSearchParams(location.search);
const path = location.pathname.replace(/\/$/, "");
const itemId = Number(document.body.dataset.itemId || path.match(/^\/items\/(\d+)$/)?.[1]);
const page = itemId ? "detail" : (path.slice(1) in pages ? path.slice(1) : (document.body.dataset.page || "home"));
const authenticatedPages = new Set(["items", "detail", "search", "graph", "admin", "favorites", "ask", "submissions"]);
const loadedScripts = new Map();
let user = null;
let csrf = "";
let toastTimer;
let graphChart;
let perfChart;

function esc(value) {
    return String(value ?? "").replace(/[&<>"']/g, character => ({
        "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
    })[character]);
}

function formatDate(value) {
    if (!value) return "—";
    const date = new Date(typeof value === "number" && value < 1e12 ? value * 1000 : value);
    return Number.isNaN(date.getTime()) ? esc(value) : date.toLocaleString("zh-CN", { hour12: false });
}

function formatNumber(value, digits = 2) {
    return value != null && Number.isFinite(Number(value)) ? Number(value).toFixed(digits) : "—";
}

function showToast(message, error = false) {
    const view = document.querySelector("#toast");
    view.textContent = message;
    view.classList.toggle("error", error);
    view.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { view.hidden = true; }, 4000);
}

async function refreshCsrf() {
    try {
        const response = await fetch("/api/me", { credentials: "same-origin", headers: { Accept: "application/json" } });
        csrf = (await response.json()).csrf || "";
        return Boolean(csrf);
    } catch {
        return false;
    }
}

async function api(pathname, method = "GET", body, retried = false) {
    const options = { method, credentials: "same-origin", headers: { Accept: "application/json" } };
    if (method !== "GET") options.headers["X-CSRF-Token"] = csrf;
    if (body instanceof FormData) {
        options.body = body;
    } else if (body !== undefined) {
        options.headers["Content-Type"] = "application/json";
        options.body = JSON.stringify(body);
    }
    const response = await fetch(pathname, options);
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
        const error = new Error(data.error || `请求失败（HTTP ${response.status}）`);
        error.status = response.status;
        if (response.status === 403 && !retried && method !== "GET" && error.message.includes("令牌")) {
            if (await refreshCsrf()) {
                try {
                    return await api(pathname, method, body, true);
                } catch {
                    throw error;
                }
            }
        }
        throw error;
    }
    if ("csrf" in data) csrf = data.csrf || "";
    return data;
}

function heading(title, detail = "", action = "") {
    return `<header class="page-heading"><div><h1>${title}</h1>${detail ? `<p>${detail}</p>` : ""}</div>${action}</header>`;
}

function panel(title, content, action = "") {
    return `<section class="panel"><header class="panel-header"><h2>${title}</h2>${action}</header>${content}</section>`;
}

function metric(label, value, hint = "") {
    return `<div class="metric"><span>${label}</span><strong>${esc(value)}</strong>${hint ? `<small>${hint}</small>` : ""}</div>`;
}

function empty(message) {
    return `<p class="empty">${message}</p>`;
}

function pill(label) {
    return `<span class="pill">${esc(label)}</span>`;
}

function itemLink(item, label = item.title) {
    return `<a href="/items/${Number(item.id)}">${esc(label)}</a>`;
}

function options(values, selected = "", blank = "") {
    const entries = blank ? [["", blank], ...Object.entries(values)] : Object.entries(values);
    return entries.map(([key, label]) => `<option value="${esc(key)}"${String(selected) === key ? " selected" : ""}>${esc(label)}</option>`).join("");
}

function itemPicker(label, name, {selected = "", blank = "请选择", required = false, ...filters} = {}) {
    return `<div class="item-picker" data-item-picker data-filters="${esc(JSON.stringify(filters))}">
        <label>${label}<select name="${name}"${required ? " required" : ""}><option value="">${blank}</option>
        ${selected ? `<option value="${esc(selected)}" selected>作品 #${esc(selected)}</option>` : ""}</select></label>
        <div class="actions"><input type="search" aria-label="按标题查找${label}" placeholder="按标题筛选" maxlength="200">
        <button class="btn-secondary" type="button" data-action="find-item">查找</button>
        <button class="btn-secondary" type="button" data-action="more-item-options" hidden>更多选项</button></div>
        <small class="print" role="status"></small>
    </div>`;
}

async function loadItemOptions(picker, append = false) {
    const select = picker.querySelector("select");
    const more = picker.querySelector('[data-action="more-item-options"]');
    const status = picker.querySelector('[role="status"]');
    const find = picker.querySelector('[data-action="find-item"]');
    if (picker.dataset.loading) return;
    picker.dataset.loading = "true";
    find.disabled = more.disabled = true;
    try {
        const query = append ? picker.dataset.query : picker.querySelector('input[type="search"]').value.trim();
        const params = new URLSearchParams({
            ...JSON.parse(picker.dataset.filters), q: query, limit: "30",
            ...(select.value ? {selected: select.value} : {}),
            ...(append ? {offset: more.dataset.offset} : {})
        });
        const {items, selected, next_offset} = await api(`/api/items/options?${params}`);
        const selection = select.value;
        if (!append) select.options.length = 1;
        const options = new Set(Array.from(select.options, option => option.value));
        for (const item of [selected, ...items].filter(Boolean)) {
            if (options.has(String(item.id))) continue;
            const text = [item.title, types[item.item_type], item.release_year, `#${item.id}`].filter(Boolean).join(" · ");
            select.add(new Option(text, item.id));
            options.add(String(item.id));
        }
        select.value = options.has(selection) ? selection : "";
        picker.dataset.query = query;
        more.hidden = next_offset == null;
        more.dataset.offset = next_offset ?? "";
        status.textContent = !append && !items.length ? "没有匹配的作品。" : "";
    } catch (error) {
        status.textContent = error.message;
    } finally {
        delete picker.dataset.loading;
        find.disabled = more.disabled = false;
    }
}

function moreButton(kind, offset, label) {
    return `<div class="subsection"><button type="button" class="btn-secondary" data-action="load-more"
        data-kind="${kind}" data-offset="${Number(offset ?? 0)}"${offset == null ? " hidden" : ""}>${label}</button></div>`;
}

function submit(label) {
    return `<button type="submit" class="btn-primary">${label}</button>`;
}

function userProfile() {
    const nav = document.querySelector("#sidebar-user");
    nav.textContent = user?.username ?? "登录 / 注册";
    document.querySelector(".avatar").textContent = user?.username?.[0]?.toUpperCase() || "C";
    document.querySelectorAll("[data-admin]").forEach(link => { link.hidden = !user?.is_admin; });
}

function editor(item = {}, forSubmission = false) {
    const action = forSubmission ? "submit-work" : (item.id ? "edit-item" : "create-item");
    return `<form class="form-grid" data-form="${action}" data-local-cover="${esc(item.cover_url?.startsWith("/") ? item.cover_url : "")}" data-id="${Number(item.id || 0)}" data-round="${Number(item.round || 1)}" data-version="${Number(item.version || 0)}">
        <label>标题<input required name="title" value="${esc(item.title)}" maxlength="200" placeholder="输入作品标题"></label>
        <label>类型<select name="item_type">${options(types, item.item_type || "movie")}</select></label>
        <label>创作者<input name="creator" value="${esc(item.creator)}" maxlength="120" placeholder="作者、导演或乐队"></label>
        <label>发行年份<input name="release_year" value="${esc(item.release_year)}" inputmode="numeric" maxlength="4" pattern="[0-9]{4}"></label>
        <label>标签<input name="tags" value="${esc(item.tags)}" maxlength="240" placeholder="例如 科幻、冒险"></label>
        ${forSubmission ? `<label>上传作品封面（JPG、PNG 或 WebP，最大 5 MB）<input type="file" name="cover_file" accept="image/jpeg,image/png,image/webp"></label>
        ${item.has_image ? '<label><input type="checkbox" name="remove_cover"> 移除上次上传的封面</label>' : ""}` : ""}
        <label>${forSubmission ? "或填写封面链接" : "封面图片链接"}<input type="url" name="cover_url" value="${esc(item.cover_url?.startsWith("/") ? "" : item.cover_url)}" maxlength="1800" placeholder="https://…"></label>
        ${forSubmission ? `<label>作品文件（选填，最大 16 MB）<input type="file" name="work_file" accept=".pdf,.txt,.jpg,.jpeg,.png,.mp3,.mp4"></label>
        <p class="print">支持文档、图片、音频和视频。文件较大时可填写下方的作品来源链接。</p>
        ${item.filename ? '<label><input type="checkbox" name="remove_file"> 移除上次的作品文件</label>' : ""}` : ""}
        <label>作品来源链接<input type="url" name="source_url" value="${esc(item.source_url)}" maxlength="1800" placeholder="https://…"></label>
        <label>${forSubmission ? "作品简介或正文" : "描述"}<textarea ${forSubmission ? "required" : ""} name="description" maxlength="5000" placeholder="写下题材、风格或你想保留的信息">${esc(item.description)}</textarea></label>
        <div>${submit(forSubmission ? "提交审核" : (item.id ? "保存修改" : "新增内容"))}</div>
    </form>`;
}

function collectionRows(collections, favoritesOnly) {
    return collections.map(collection => `<li><div class="wide"><div class="panel-header">
        <strong>${esc(collection.name)}</strong><button type="button" class="btn-danger-soft" data-action="delete-collection" data-id="${Number(collection.id)}">删除分组</button>
        </div>${collection.items.map(item => `<div class="actions">${itemLink(item)}<button class="btn-secondary" type="button"
            data-action="remove-member" data-collection="${Number(collection.id)}" data-id="${Number(item.id)}">移出</button></div>`).join("")}
        <form class="toolbar subsection" data-form="add-member" data-id="${Number(collection.id)}">
            ${itemPicker("加入作品", "item_id", {required: true, collection: collection.id, favorited: Number(favoritesOnly)})}
            ${submit("加入分组")}</form></div></li>`).join("");
}

function collectionsPanel({collections, next_offset}, favoritesOnly = false) {
    return panel("收藏分组", `<form class="toolbar" data-form="create-collection">
        <label class="grow">分组名称<input name="name" required maxlength="80" placeholder="例如 科幻与未来"></label>${submit("新建分组")}</form>
        <ul class="collection-list" id="collection-list">${collectionRows(collections, favoritesOnly)}</ul>
        ${!collections.length ? empty("尚未创建分组。") : ""}
        ${moreButton("collections", next_offset, "加载更多分组")}`);
}

function graphFilters(start, depth, relation, required = false) {
    return `${itemPicker("从哪部作品开始", "start", {selected: start, required, blank: required ? "请选择" : "不限作品范围"})}
        <label>查找范围<select name="depth">${options({ 1: "直接关联", 2: "延伸两层", 3: "延伸三层" }, depth)}</select></label>
        <label>关联类别<select name="relation_type">${options(relations, relation, "全部关联")}</select></label>`;
}

function loadScript(name) {
    if (!loadedScripts.has(name)) {
        const promise = new Promise((resolve, reject) => {
            const script = document.createElement("script");
            script.src = name === "cytoscape" ? document.body.dataset.graphScript : document.body.dataset.performanceScript;
            script.onload = resolve;
            script.onerror = reject;
            document.head.append(script);
        });
        loadedScripts.set(name, promise);
    }
    return loadedScripts.get(name);
}

function pathMarkup(paths) {
    if (!paths.length) return empty("没有符合当前条件的关联路径。");
    return `<ol class="path-list">${paths.map(path => `<li><strong>${Number(path.depth)} 跳</strong><br>${
        path.ids.map((id, index) => {
            const relation = index ? path.relations[index - 1] : "";
            return `${relation ? ` <span>— ${esc(relations[relation] || relation)} →</span> ` : ""}${itemLink({ id, title: path.titles[index] })}`;
        }).join("")
    }</li>`).join("")}</ol>`;
}

async function drawGraph(paths, start) {
    const plot = document.querySelector("#graph-plot");
    if (!paths.length) return;
    try {
        await loadScript("cytoscape");
    } catch {
        plot.insertAdjacentHTML("afterend", '<p class="notice">关系图组件暂不可用，下方仍可查看关联路径。</p>');
        return;
    }
    if (!plot.isConnected) return;
    const nodes = new Map();
    const edges = new Map();
    for (const path of paths) {
        path.ids.forEach((entry, index) => {
            const id = String(entry);
            nodes.set(id, { data: { id, label: path.titles[index], root: id === String(start) ? 1 : 0 } });
            if (index) {
                const source = String(path.ids[index - 1]);
                const relation = path.relations[index - 1];
                const edgeId = `edge-${source}-${id}-${relation}`;
                edges.set(edgeId, { data: { id: edgeId, source, target: id, label: relations[relation] || relation } });
            }
        });
    }
    plot.hidden = false;
    graphChart?.destroy();
    graphChart = window.cytoscape({
        container: plot,
        elements: [...nodes.values(), ...edges.values()],
        style: [
            { selector: "node", style: { "background-color": "#a68dee", "border-width": 2, "border-color": "#6c54bd", label: "data(label)", "text-wrap": "wrap", "text-max-width": 110, "text-margin-y": 7, "font-size": 11, "text-valign": "bottom", "text-background-color": "#fff", "text-background-opacity": .9, "text-background-padding": 2, color: "#261d3a" } },
            { selector: "node[root = 1]", style: { "background-color": "#9cf0cb", "border-color": "#337152", width: 38, height: 38 } },
            { selector: "edge", style: { width: 1.6, "line-color": "#a79bb9", "target-arrow-color": "#806fa5", "target-arrow-shape": "triangle", "curve-style": "bezier", label: "data(label)", "font-size": 9, "text-background-opacity": .92, "text-background-color": "#fff", "text-background-padding": 2 } }
        ],
        layout: { name: "breadthfirst", directed: true, roots: [`#${Number(start)}`], fit: true, padding: 35, spacingFactor: 1.25 },
        maxZoom: 2.5
    });
    graphChart.on("tap", "node", event => { location.href = `/items/${Number(event.target.id())}`; });
}

async function renderGraph() {
    const start = Number(queryParams.get("start")) || "";
    const depth = queryParams.get("depth") || "3";
    const relation = queryParams.get("relation_type") || "";
    main.innerHTML = heading("作品关联", "从一部作品出发，看看还能发现哪些相关内容。")
        + panel("选择作品", `<form class="filters" action="/graph" method="get">
            ${graphFilters(start, depth, relation, true)}${submit("查找关联")}</form>`)
        + `<div class="subsection" id="graph-results" aria-live="polite">${start ? '<p class="loading">正在查询关联路径…</p>' : ""}</div>`;
    void loadItemOptions(main.querySelector("[data-item-picker]"));
    if (!start) return;
    const args = new URLSearchParams({ depth });
    if (relation) args.set("relation_type", relation);
    const result = await api(`/api/items/${start}/graph?${args}`);
    const elapsed = !user.is_admin || result.elapsed_ms == null ? "" : ` · ${formatNumber(result.elapsed_ms, 3)} ms`;
    document.querySelector("#graph-results").innerHTML = panel("关联路径",
        '<div class="graph-container" id="graph-plot" role="img" aria-label="作品连接关系图" hidden></div>'
        + `<div class="paths">${pathMarkup(result.paths)}</div>`,
        `<span class="source">${result.paths.length} 条路径${elapsed}</span>`);
    await drawGraph(result.paths, start);
}

const strategies = { none: "无显式索引", scan: "无显式索引", forward: "前向复合索引", cover: "覆盖索引", covering: "覆盖索引",
    production_baseline: "保留唯一约束及其他索引", production_cover: "增加 idx_links_cover" };

async function drawPerf(results) {
    const plot = document.querySelector("#performance-plot");
    try {
        await loadScript("echarts");
    } catch {
        plot.insertAdjacentHTML("afterend", '<p class="notice">图表组件暂不可用，下方仍可查看原始结果。</p>');
        return;
    }
    if (!plot.isConnected) return;
    const datasets = [...new Set(results.map(row => row.dataset))];
    const schemes = [...new Set(results.map(row => row.strategy))];
    plot.hidden = false;
    perfChart?.dispose();
    perfChart = window.echarts.init(plot);
    perfChart.setOption({
        color: ["#6d49c4", "#37956d", "#cb7b33"], tooltip: { trigger: "axis", confine: true },
        legend: { bottom: 5 }, grid: { left: 57, right: 20, top: 29, bottom: 75 },
        xAxis: { type: "category", data: datasets }, yAxis: { type: "value", name: "中位延迟（ms）" },
        series: schemes.map(scheme => ({
            name: strategies[scheme] || scheme, type: "bar", barMaxWidth: 48,
            data: datasets.map(dataset => results.find(row => row.dataset === dataset && row.strategy === scheme)?.median_ms ?? null)
        }))
    });
}

function retrievalTable(retrieval) {
    if (!retrieval || !Object.keys(retrieval).length) return empty("当前还没有保存检索评测结果。");
    const summary = retrieval.metrics || retrieval.results || retrieval;
    let rows = Array.isArray(summary) ? summary : Object.entries(summary)
        .filter(([, metrics]) => metrics && !Array.isArray(metrics) && typeof metrics === "object")
        .map(([mode, metrics]) => ({ mode, ...metrics }));
    rows = rows.filter(row => row && (row.recall_at_5 != null || row.recall_at_5_mean != null || row.recall5 != null || row.recall != null || row["Recall@5"] != null));
    if (!rows.length) return `<details><summary>查看评测原始结果</summary><pre>${esc(JSON.stringify(retrieval, null, 2))}</pre></details>`;
    const body = rows.map(row => `<tr><td>${esc(modes[row.mode] || row.mode || row.label || "—")}</td>
        <td>${formatNumber(row.recall_at_5 ?? row.recall_at_5_mean ?? row.recall5 ?? row.recall ?? row["Recall@5"], 3)}</td>
        <td>${formatNumber(row.mrr_at_5 ?? row.mrr5 ?? row.mrr ?? row["MRR@5"], 3)}</td>
        <td>${formatNumber(row.median_ms ?? row.latency_median_ms, 3)}</td>
        <td>${formatNumber(row.p95_ms ?? row.latency_p95_ms, 3)}</td></tr>`).join("");
    return `${retrieval.model ? `<p class="print">评测模型 ${esc(retrieval.model)}</p>` : ""}<div class="table-wrap"><table><thead><tr><th>检索方式</th><th>Recall@5</th><th>MRR@5</th><th>中位延迟（ms）</th><th>P95（ms）</th></tr></thead><tbody>${body}</tbody></table></div>`;
}

function graphResultTable(results) {
    const rows = results.map(row => {
        const plan = Array.isArray(row.plan) ? row.plan.map(line => Array.isArray(line) ? line.join(" ") : typeof line === "object" ? JSON.stringify(line) : line).join("\n") : row.plan;
        return `<tr><td>${esc(row.dataset)}<br><small class="source">${Number(row.nodes || 0).toLocaleString()} 节点 · ${Number(row.edges || 0).toLocaleString()} 边</small></td>
            <td>${esc(strategies[row.strategy] || row.strategy)}</td><td>${formatNumber(row.median_ms, 3)}</td><td>${formatNumber(row.p95_ms, 3)}</td>
            <td><details><summary>执行计划</summary><pre>${esc(plan)}</pre>${row.sql ? `<pre>${esc(row.sql)}</pre>` : ""}</details></td></tr>`;
    }).join("");
    return `<div class="table-wrap"><table><thead><tr><th>数据集</th><th>索引方案</th><th>中位延迟（ms）</th><th>P95（ms）</th><th>SQL 与计划</th></tr></thead><tbody>${rows}</tbody></table></div>`;
}

function searchScopeTable(report) {
    const rows = report.measurements.map(row => `<tr><td>${formatNumber(row.public_percent, 0)}%</td>
        <td>${formatNumber(row.visible_items, 0)}</td><td>${formatNumber(row.median_request_bytes, 0)}</td>
        <td>${formatNumber(row.median_ms, 3)}</td><td>${formatNumber(row.p95_ms, 3)}</td></tr>`).join("");
    return `<p class="print">${formatNumber(report.items, 0)} 部作品 · ${formatNumber(report.owners, 0)} 位所有者 · 每组 ${formatNumber(report.repetitions, 0)} 次</p>
        <div class="table-wrap"><table><thead><tr><th>公开比例</th><th>可见作品</th><th>请求体（字节）</th><th>中位延迟（ms）</th><th>P95（ms）</th></tr></thead><tbody>${rows}</tbody></table></div>
        <p class="print">使用合成向量，耗时衡量 SQLite 和 Chroma 的检索链路。</p>`;
}

function consistencyTable(report) {
    const rows = report.results.map(row => `<tr><td>${esc(row.scenario)}</td><td>${formatNumber(row.request_ms, 2)}</td>
        <td>${formatNumber(row.sync_ms, 2)}</td><td>${row.passed ? "通过" : "失败"}</td></tr>`).join("");
    return `<p class="print">评测模型 ${esc(report.model)}</p><div class="table-wrap"><table><thead>
        <tr><th>同步场景</th><th>业务请求（ms）</th><th>索引同步（ms）</th><th>结果</th></tr></thead><tbody>${rows}</tbody></table></div>`;
}

async function renderPerformance() {
    const { results = [], production = [], retrieval, search_scope, consistency } = await api("/api/performance");
    const chart = '<div class="chart" id="performance-plot" role="img" aria-label="不同索引的查询延迟柱状图" hidden></div>';
    main.innerHTML = heading("数据库性能中心", "查看独立实验库里的索引对照、SQL 执行计划和检索评测结果。")
        + `<div class="stack">${production.length ? panel("正式表结构下的覆盖索引对照", graphResultTable(production)) : ""}
        ${panel("递归查询索引对照", results.length ? chart + graphResultTable(results) : empty("当前还没有保存索引性能实验结果。"))}
        ${panel("检索质量", retrievalTable(retrieval))}
        ${search_scope?.measurements?.length ? panel("语义检索规模实验", searchScopeTable(search_scope)) : ""}
        ${consistency?.results?.length ? panel("向量同步与故障恢复", consistencyTable(consistency)) : ""}</div>`;
    if (results.length) await drawPerf(results);
}

function statusPill(value) {
    const normalized = String(value).toLowerCase();
    if (typeof value === "boolean" || ["ok", "online", "up", "down", "error", "offline", "unavailable"].includes(normalized)) {
        const available = value === true || ["ok", "online", "up"].includes(normalized);
        return `<span class="pill status-${available ? "good" : "bad"}">${available ? "正常" : "不可用"}</span>`;
    }
    return pill(value ?? "未知");
}

async function renderAdmin(refreshChecks = false) {
    if (!user.is_admin) {
        main.innerHTML = heading("数据库管理") + panel("管理员权限", empty("当前账号没有数据库管理权限。"));
        return;
    }
    const selected = queryParams.get("review") || "pending";
    const [status, queue, catalog] = await Promise.all([api("/api/admin/status?summary=1"),
        api("/api/admin/submissions?status="+encodeURIComponent(selected)),
        api("/api/admin/catalog?"+new URLSearchParams({q:queryParams.get("q") || "", page:queryParams.get("page") || "1"}))]);
    const services = checks => ["sqlite", "redis", "chroma"].map(service => `<li>
        <div class="record-body"><strong>${({ sqlite: "SQLite", redis: "Redis", chroma: "Chroma" })[service]}</strong></div>
        ${statusPill(checks[service] || "待检查")}</li>`).join("");
    const statusNames = { pending: "待处理", processing: "处理中", done: "已完成", skipped: "已跳过", failed: "失败" };
    const jobs = (status.jobs || []).map(job => `<tr><td>${Number(job.id)}</td><td>${Number(job.item_id)} · V${Number(job.target_version)}</td>
        <td>${esc(job.operation)}</td><td>${pill(statusNames[job.status] || job.status)}</td><td>${Number(job.attempts || 0)}</td>
        <td>${esc(job.last_error || "—")}</td></tr>`).join("");
    const labels = { missing: "待加入搜索", stale: "待更新搜索", outdated: "待更新搜索", orphan: "无对应作品", orphans: "无对应作品", checked_at: "核对时间" };
    const checks = consistency => consistency && typeof consistency === "object"
        ? `<ul class="path-list">${Object.entries(consistency).map(([key, value]) => `<li><strong>${labels[key] || esc(key)}</strong> · ${key === "checked_at" ? formatDate(value) : esc(Array.isArray(value) ? value.length : (typeof value === "object" && value ? JSON.stringify(value) : value))}</li>`).join("")}</ul>`
        : empty(esc(consistency || "运行索引核对后查看版本差异。"));
    main.innerHTML = heading("数据库管理", "检查服务连接、异步索引状态和缓存恢复情况。",
        '<button class="btn-secondary" type="button" data-action="refresh-admin">刷新状态</button>')
        + adminOverview(status.overview, queue, selected, catalog)
        + `<div class="tile-grid">${metric("等待同步", status.pending ?? 0)}${metric("失败任务", status.failed ?? 0)}${metric("已同步内容", status.synced ?? 0)}</div>
        <div class="split">${panel("数据库连接", `<ul id="admin-services" class="record-list">${services(status)}</ul>
            <div class="subsection">SQLite 文件大小：${formatNumber(Number(status.db_bytes || 0) / 1024, 1)} KiB<br>最近索引更新：${formatDate(status.index_updated_at)}</div>`)}
            ${panel("索引一致性", `<div id="admin-checks" aria-live="polite"><p class="loading">正在后台检查…</p></div><div class="actions subsection">
                <button class="btn-primary" type="button" data-action="admin-reconcile">核对索引</button>
                <button class="btn-secondary" type="button" data-action="admin-retry">重试失败任务</button>
                <button class="btn-secondary" type="button" data-action="admin-rebuild">重建热门榜</button></div>`)}
        </div><div class="subsection">${panel("最近的同步任务", jobs ? `<div class="table-wrap"><table><thead><tr><th>任务</th><th>作品和版本</th><th>操作</th><th>状态</th><th>尝试次数</th><th>错误信息</th></tr></thead><tbody>${jobs}</tbody></table></div>` : empty("没有任务记录。"))}</div>`;
    const servicesView = document.querySelector("#admin-services");
    const checkView = document.querySelector("#admin-checks");
    const endpoint = "/api/admin/checks" + (refreshChecks ? "?refresh=1" : "");
    api(endpoint).then(result => {
        if (result.checking) {
            checkView.textContent = "检查正在进行，稍后可刷新查看结果。";
            return;
        }
        servicesView.innerHTML = services({...status, ...result});
        checkView.innerHTML = checks(result.consistency);
    }).catch(error => { checkView.innerHTML = empty(esc(error.message)); });
}

function safeNext(value) {
    if (value && /^\/(?![\/\\])[\w/?&%=.\-]*$/.test(value)) return value;
    return "/";
}

function renderAuth() {
    if (user) {
        main.innerHTML = `<div class="auth-shell">${heading("我的账户")}
            ${panel(esc(user.username), `<p>${user.is_admin ? "管理员" : "普通用户"}</p>
            <button type="button" class="btn-secondary" data-action="logout">退出登录</button>`)}</div>`;
        return;
    }
    const form = action => `<form class="form-grid" data-form="${action}">
        <label>用户名<input name="username" required minlength="3" maxlength="40" autocomplete="username"></label>
        <label>密码<input name="password" type="password" required minlength="8" maxlength="128" autocomplete="${action === "login" ? "current-password" : "new-password"}"></label>
        <div>${submit(action === "login" ? "登录" : "创建账号")}</div></form>`;
    const register = queryParams.get("mode") === "register";
    const destination = encodeURIComponent(safeNext(queryParams.get("next")));
    main.innerHTML = `<div class="auth-spread"><div class="auth-art" aria-hidden="true"></div>
        <section class="auth-form"><h1>${register ? "创建账号" : "欢迎回来"}</h1>
        <p>${register ? "用户名 3–40 个字符，密码 8–128 个字符。" : "登录你的灵感橱窗。"}</p>
        ${form(register ? "register" : "login")}
        <a class="auth-switch" href="/auth?mode=${register ? "login" : "register"}&amp;next=${destination}">${register ? "已有账号？去登录" : "还没有账号？去注册"} →</a></section></div>`;
}

const renderPages = {
    home: libraryHome, items: libraryItems, detail: libraryDetail, search: librarySearch,
    graph: renderGraph, performance: renderPerformance, admin: renderAdmin, auth: renderAuth,
    favorites: libraryFavorites, ask: libraryAsk, submissions: submissionPage
};

async function renderPage() {
    const title = pages[page] || pages.home;
    document.querySelector("#breadcrumb").textContent = title;
    document.title = `${title} · CyberShelf`;
    document.querySelector(`[data-nav="${page === "detail" ? "items" : page}"]`)?.setAttribute("aria-current", "page");
    userProfile();
    main.setAttribute("aria-busy", "true");
    try {
        if (!user && authenticatedPages.has(page)) {
            const next = encodeURIComponent(location.pathname + location.search);
            main.innerHTML = heading(title) + panel("请先登录", empty("登录后即可访问此页面。") + `<a class="btn-primary" href="/auth?next=${next}">登录 / 注册</a>`);
        } else {
            await (renderPages[page] || renderHome)();
        }
    } catch (error) {
        main.innerHTML = heading(title) + `<p class="notice notice-error" role="alert">${esc(error.message)}</p>`;
    } finally {
        main.setAttribute("aria-busy", "false");
        main.querySelector(".page-heading")?.setAttribute("aria-live", "polite");
        main.focus();
    }
}

document.addEventListener("focusin", event => {
    if (!event.target.matches('[data-item-picker] select')) return;
    const picker = event.target.closest("[data-item-picker]");
    if (!Object.hasOwn(picker.dataset, "query")) void loadItemOptions(picker);
});

document.addEventListener("keydown", event => {
    if (event.key !== "Enter" || event.isComposing || !event.target.matches('[data-item-picker] input[type="search"]')) return;
    event.preventDefault();
    void loadItemOptions(event.target.closest("[data-item-picker]"));
});

document.addEventListener("submit", async event => {
    const form = event.target.closest("form[data-form]");
    if (!form) return;
    event.preventDefault();
    const values = Object.fromEntries(new FormData(form));
    const buttons = form.querySelectorAll("button[type=submit]");
    if (form.dataset.busy === "true") return;
    form.dataset.busy = "true";
    buttons.forEach(button => { button.disabled = true; });
    const id = Number(form.dataset.id);
    try {
        switch (form.dataset.form) {
            case "login":
            case "register": {
                ({ user } = await api(`/api/${form.dataset.form}`, "POST", values));
                if (user) location.assign(safeNext(queryParams.get("next")));
                else await renderPage();
                return;
            }
            case "create-item": {
                const { item } = await api("/api/items", "POST", values);
                if (item?.id) location.assign(`/items/${Number(item.id)}`);
                else await renderPage();
                return;
            }
            case "submit-work": {
                const data = new FormData(form);
                data.set("round", form.dataset.round);
                await api(id ? `/api/submissions/${id}` : "/api/submissions", "POST", data);
                showToast("已提交，审核结果会显示在我的投稿中。");
                break;
            }
            case "review-work": {
                const decision = event.submitter?.value;
                if (!decision) return;
                if (decision === "return" && !values.note.trim()) {
                    form.elements.note.focus();
                    showToast("请写下退回原因，方便投稿人修改。", true);
                    return;
                }
                await api(`/api/admin/submissions/${id}/review`, "POST", {decision, note: values.note, round: Number(form.dataset.round)});
                showToast(decision === "approve" ? "作品已正式入库。" : "已退回给投稿人。");
                break;
            }
            case "edit-item":
                if (!values.cover_url && form.dataset.localCover) delete values.cover_url;
                await api(`/api/items/${id}`, "PUT", { ...values, version: Number(form.dataset.version) });
                showToast("修改已保存。");
                break;
            case "create-collection":
                await api("/api/collections", "POST", values);
                showToast("分组已创建。");
                break;
            case "add-member":
                await api(`/api/collections/${id}/items/${Number(values.item_id)}`, "POST");
                showToast("已加入分组。");
                break;
            case "add-link":
                await api("/api/links", "POST", { ...values, from_item_id: itemId, to_item_id: Number(values.to_item_id) });
                showToast("关联已保存。");
                break;
            case "comment":
                renderEngagement(await api(`/api/items/${itemId}/comments`, "POST", values));
                form.reset();
                return;
            case "ask":
                await showAnswer(values);
                return;
            default:
                return;
        }
        await renderPage();
    } catch (error) {
        showToast(error.message, true);
    } finally {
        delete form.dataset.busy;
        buttons.forEach(button => { button.disabled = false; });
    }
});

document.addEventListener("click", async event => {
    const button = event.target.closest("button[data-action]");
    if (!button) return;
    const action = button.dataset.action;
    if (action === "toggle-navigation") {
        const open = document.querySelector("#navigation").classList.toggle("open");
        button.setAttribute("aria-expanded", String(open));
        return;
    }
    const id = Number(button.dataset.id);
    button.disabled = true;
    try {
        switch (action) {
            case "find-item":
            case "more-item-options":
                await loadItemOptions(button.closest("[data-item-picker]"), action === "more-item-options");
                return;
            case "load-more":
                await loadMore(button);
                return;
            case "favorite":
                renderEngagement(await api(`/api/items/${itemId}/favorite`, button.dataset.saved === "true" ? "DELETE" : "PUT"));
                return;
            case "older-comments": {
                const result = await api(`/api/items/${itemId}/comments?before=${Number(button.dataset.before)}`);
                button.remove();
                document.querySelector("#comments").insertAdjacentHTML("beforeend", commentList(result));
                return;
            }
            case "delete-comment":
                renderEngagement(await api(`/api/items/${itemId}/comments/${id}`, "DELETE"));
                return;
            case "delete-item":
                if (!window.confirm("删除这部作品？")) return;
                await api(`/api/items/${id}`, "DELETE", { version: Number(button.dataset.version) });
                location.assign("/items");
                return;
            case "delete-collection":
                if (!window.confirm("删除这个收藏分组？")) return;
                await api(`/api/collections/${id}`, "DELETE");
                showToast("分组已删除。");
                break;
            case "remove-member":
                await api(`/api/collections/${Number(button.dataset.collection)}/items/${id}`, "DELETE");
                showToast("已移出分组。");
                break;
            case "delete-link":
                await api(`/api/links/${id}`, "DELETE");
                showToast("关联已删除。");
                break;
            case "logout":
                await api("/api/logout", "POST");
                location.assign("/");
                return;
            case "refresh-admin":
                await renderAdmin(true);
                return;
            case "admin-reconcile":
            case "admin-retry":
            case "admin-rebuild": {
                const operation = action.slice("admin-".length);
                const result = await api(`/api/admin/${operation}`, "POST");
                showToast(result.message || "操作完成。");
                await renderAdmin(true);
                return;
            }
            default:
                return;
        }
        await renderPage();
    } catch (error) {
        showToast(error.message, true);
    } finally {
        button.disabled = false;
    }
});

window.addEventListener("resize", () => {
    perfChart?.resize();
    graphChart?.resize();
});

document.addEventListener("error", event => {
    if (event.target.matches?.("img[data-cover]")) event.target.remove();
}, true);

if (page === "detail") {
    setInterval(async () => {
        const heat = document.querySelector(".heat-chip");
        if (!user || document.hidden || !heat) return;
        try {
            const data = await api(`/api/items/${itemId}/engagement?rank_only=1`);
            if (data.rank) heat.textContent = `热榜第 ${Number(data.rank)} 名 · ${Number(data.heat)} 热度`;
        } catch { /* Keep the last displayed ranking if the network is unavailable. */ }
    }, 15000);
}

api("/api/me").then(async result => {
    user = result.user || null;
    await renderPage();
}).catch(error => {
    main.innerHTML = `<p class="notice notice-error" role="alert">${esc(error.message)}</p>`;
    main.setAttribute("aria-busy", "false");
});
