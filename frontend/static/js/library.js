function cover(item, eager = false) {
    const type = Object.hasOwn(types, item.item_type) ? item.item_type : "other";
    const local = /^\/(?:api\/submissions\/\d+\/cover|static\/images\/originals\/work-\d+\.webp)$/.test(item.cover_url || "");
    const url = local || /^https:\/\//i.test(item.cover_url || "") ? item.cover_url : "";
    return `<span class="cover-art cover-${type}">
        ${url ? `<img src="${esc(url)}" alt="" ${eager ? "" : 'loading="lazy"'} referrerpolicy="no-referrer" data-cover>` : ""}
        <span class="cover-caption">${esc(types[type])}</span></span>`;
}

function mediaCard(item) {
    const byline = [item.creator, item.release_year].filter(Boolean).join(" · ");
    return `<a class="media-card" href="/items/${Number(item.id)}">${cover(item)}
        <span class="card-body"><strong>${esc(item.title)}</strong>${byline ? `<small>${esc(byline)}</small>` : ""}</span></a>`;
}

function gallery(items, message) {
    return items.length ? `<div class="gallery">${items.map(mediaCard).join("")}</div>` : empty(message);
}

async function libraryHome() {
    const hero = `<section class="hero"><div class="hero-copy"><h1>好作品，<br><em>慢慢发现。</em></h1>
        <p>在电影、书页与唱片之间，找到你的下一部收藏。</p>
        ${user ? `<form class="hero-search" method="get" action="/search">
        <input name="q" aria-label="搜索作品" placeholder="搜索作品、作者或主题" required maxlength="240">${submit("搜索")}</form>`
            : '<div class="hero-actions"><a class="hero-button" href="/auth">登录或注册 <span aria-hidden="true">↗</span></a></div>'}</div>
        <div class="hero-art" aria-hidden="true"><div class="record-disc"></div>
        <img class="album-sleeve" src="/static/images/originals/work-26.webp" alt="">
        <img class="poster-print" src="/static/images/originals/work-07.webp" alt="">
        <img class="book-jacket" src="/static/images/originals/work-38.webp" alt=""></div></section>`;
    main.innerHTML = hero;
    if (!user) {
        main.insertAdjacentHTML("beforeend", `<header class="section-head"><h2>浏览分类</h2></header>
            <nav class="category-shelves" aria-label="作品分类">${Object.entries(types).map(([type, name]) =>
                `<a href="/auth?next=${encodeURIComponent("/items?type=" + type)}"><span class="shelf-image cover-${type}" aria-hidden="true"></span>
                <strong>${esc(name)}</strong><span aria-hidden="true">↗</span></a>`).join("")}</nav>`);
        return;
    }
    main.insertAdjacentHTML("beforeend", '<div id="home-recent"><p class="loading">正在加载作品…</p></div><div id="home-trending" class="subsection"></div>');
    const recent = document.querySelector("#home-recent");
    const trendingSection = document.querySelector("#home-trending");
    const loadRecent = api("/api/items?sort=created&limit=6").then(({ items, categories }) => {
        recent.innerHTML = `<nav class="category-bar" aria-label="作品分类">${Object.keys(types).filter(type => categories[type]).map(type => `<a href="/items?type=${encodeURIComponent(type)}">${esc(types[type])}</a>`).join("")}</nav>`
            + '<header class="section-head"><h2>最近加入</h2><a href="/items">浏览全部 →</a></header>'
            + gallery(items, "馆藏还没有作品。");
    }).catch(error => { recent.innerHTML = empty(esc(error.message)); });

    const loadTrending = api("/api/hot").then(({ items: hotItems, source }) => {
        const trending = hotItems.slice(0, 6).map(row => `<li><span class="rank-number">${Number(row.rank)}</span>
            <div class="record-body">${itemLink(row)} <small>${esc(types[row.item_type])}</small></div>
            <span class="print">${Number(row.heat)} 热度</span></li>`).join("");
        const sources = { redis: "Redis 缓存", sqlite: "SQLite 计算" };
        trendingSection.innerHTML = panel("现在热门", trending ? `<ol class="ranked">${trending}</ol>` : empty("还没有热门作品。"),
            sources[source] ? pill(sources[source]) : "");
    }).catch(error => { trendingSection.innerHTML = panel("现在热门", empty(esc(error.message))); });
    await Promise.all([loadRecent, loadTrending]);
}

async function libraryItems() {
    const filter = queryParams.get("type") || "";
    const params = new URLSearchParams({ type: filter, limit: "12", sort: "created", page: queryParams.get("page") || "1" });
    for (const key of ["after","before"]) {
        if (queryParams.has(key)) {
            params.set(key, queryParams.get(key));
            params.set("counts","0");
        }
    }
    const { items, page, total, prev_cursor, next_cursor } = await api(`/api/items?${params}`);
    const catalogStart = filter ? `/items?type=${encodeURIComponent(filter)}` : "/items";
    const pageLink = (to, key, cursor, label) => {
        const target = new URLSearchParams({page: String(to)});
        target.set(key,cursor);
        if (filter) target.set("type", filter);
        return `<a href="/items?${esc(target)}">${label}</a>`;
    };
    const filters = [["", "全部"], ...Object.entries(types)].map(([key, name]) =>
        `<a href="/items${key ? "?type=" + key : ""}"${key === filter ? ' aria-current="page"' : ""}>${esc(name)}</a>`).join("");
    main.innerHTML = heading("馆藏", "", total == null ? "" : `<span class="catalog-count">共 <b>${Number(total)}</b> 部作品</span>`)
        + `<nav class="category-bar catalog-tabs" aria-label="作品类别">${filters}</nav>`
        + (!items.length && params.has("counts")
            ? `<p class="empty">这一页已没有作品。<a href="${catalogStart}">返回分类首页</a></p>`
            : gallery(items, "这一类别暂时没有作品。"))
        + (prev_cursor || next_cursor ? `<nav class="search-tabs" aria-label="馆藏分页">${prev_cursor ? pageLink(Math.max(1,page-1),"before",prev_cursor,"上一页") : ""}
            <span>第 ${page} 页</span> ${next_cursor ? pageLink(page+1,"after",next_cursor,"下一页") : ""}</nav>` : "");
    if (user.is_admin) {
        const collections = await api("/api/collections");
        main.innerHTML += `<div class="subsection split">${panel("发布作品", editor())}${collectionsPanel(collections)}</div>`;
    }
}

async function libraryDetail() {
    const data = await api(`/api/items/${itemId}`);
    const { item } = data;
    const canEditLinks = user.is_admin;
    const byline = [types[item.item_type], item.creator, item.release_year].filter(Boolean).map(esc).join(" · ");
    const tags = (item.tags || "").split(/[、，,]/).map(tag => tag.trim()).filter(Boolean).map(pill).join(" ");
    main.innerHTML = `<section class="detail-intro">${cover(item, true)}<div>
        <a href="/items" class="print">← 返回馆藏</a><h1>${esc(item.title)}</h1><p>${byline}</p>
        ${tags}<div class="subsection" id="engagement-summary" aria-live="polite"></div></div></section>`
        + `<div class="split"><div class="stack">${panel("关于这部作品", `<p class="content-text">${esc(item.description || "暂未提供简介。")}</p>
        ${data.attachment ? `<p><a href="/api/submissions/${Number(data.attachment.submission_id)}/file" download>下载作品文件 · ${esc(data.attachment.filename)}</a></p>` : ""}
        ${/^https:\/\//i.test(item.source_url || "") ? `<a href="${esc(item.source_url)}" rel="noopener noreferrer" target="_blank">作品来源 ↗</a>` : ""}`)}
        ${panel("评论", `<div id="comments"></div><form class="form-grid subsection" data-form="comment">
        <label>写下你的想法<textarea name="body" required maxlength="1000"></textarea></label>${submit("发表评论")}</form>`)}</div>
        <div class="stack">${panel("相关作品", '<div id="detail-related"><p class="loading">正在加载关联作品…</p></div>',
            `<a href="/graph?start=${itemId}">查看关联 →</a>`)}<div id="edit-details"></div></div></div>`;
    renderEngagement(data);
    const relatedView = document.querySelector("#detail-related");
    api(`/api/items/${itemId}/links`).then(({ links }) => {
        const related = links.map(link => `<li><div class="record-body">${itemLink({ id: link.to_item_id, title: link.to_title })}
            <p>${esc(link.reason)}</p></div>${pill(relations[link.relation_type] || link.relation_type)}
            ${canEditLinks ? `<button class="btn-danger-soft" type="button" data-action="delete-link" data-id="${Number(link.id)}">移除</button>` : ""}</li>`).join("");
        relatedView.innerHTML = related ? `<ul class="record-list">${related}</ul>` : empty("暂时没有关联作品。");
    }).catch(error => { relatedView.innerHTML = empty(esc(error.message)); });
    if (!user.is_admin) return;
    const { revisions } = await api(`/api/items/${itemId}/revisions`);
    const editDetails = document.querySelector("#edit-details");
    editDetails.innerHTML = panel("编辑作品", editor(item),
        `<button type="button" class="btn-danger-soft" data-action="delete-item" data-id="${itemId}" data-version="${Number(item.version)}">下架</button>`)
        + `<div class="subsection">${panel("编辑记录", `<ul class="path-list">${revisions.map(revision =>
            `<li><details><summary>第 ${Number(revision.version)} 版 · ${formatDate(revision.created_at)}</summary>
            <p><strong>${esc(revision.title)}</strong> ${esc(revision.creator)} ${esc(revision.release_year)}</p>
            <p>${esc(revision.description)}</p></details></li>`).join("")}</ul>`)}</div>`;
    if (!canEditLinks) return;
    editDetails.insertAdjacentHTML("beforeend", `<div class="subsection">${panel("添加关联", `<form class="form-grid" data-form="add-link">
          ${itemPicker("关联作品", "to_item_id", {required: true, ...(item.owner_id !== user.id ? {public: 1} : !item.is_public ? {owned: 1} : {}), exclude: itemId})}
          <label>关联方式<select name="relation_type">${options(relations)}</select></label>
          <label>理由<input name="reason" maxlength="500"></label>${submit("添加")}</form>`)}</div>`);
}

function renderEngagement(data) {
    const summary = document.querySelector("#engagement-summary");
    const comments = document.querySelector("#comments");
    if (!summary || !comments) return;
    summary.innerHTML = `${data.rank ? `<span class="heat-chip">热榜第 ${Number(data.rank)} 名 <span>${Number(data.heat)} 热度</span></span>` : ""}
        <div class="engagement-actions"><button type="button" class="btn-primary" data-action="favorite" data-saved="${Boolean(data.favorited)}">
        ${data.favorited ? "已收藏 · 取消" : "加入收藏"}</button>
        <span class="print">${Number(data.favorite_count)} 人收藏 · ${Number(data.comment_count)} 条评论</span></div>`;
    comments.innerHTML = data.comments.length ? commentList(data) : empty("还没有评论。");
}

function commentList(data) {
    return data.comments.map(entry => `<article class="comment">
        <strong>${esc(entry.username)}</strong> <small class="print">${formatDate(entry.created_at)}</small>
        <p>${esc(entry.body)}</p>
        ${entry.can_delete ? `<button class="btn-danger-soft" type="button" data-action="delete-comment" data-id="${Number(entry.id)}">删除评论</button>` : ""}</article>`).join("")
        + (data.next_before ? `<button type="button" class="btn-secondary" data-action="older-comments" data-before="${Number(data.next_before)}">查看更早的评论</button>` : "");
}

async function libraryFavorites() {
    const [favorites, collections] = await Promise.all([api("/api/favorites"), api("/api/collections")]);
    main.innerHTML = heading("我的收藏", "在作品页面点「加入收藏」，就能在这里找到它。")
        + (favorites.items.length ? `<div class="gallery" id="favorite-list">${favorites.items.map(mediaCard).join("")}</div>`
            : empty("你还没有收藏作品。"))
        + moreButton("favorites", favorites.next_offset, "加载更多收藏")
        + `<div class="subsection">${collectionsPanel(collections, true)}</div>`;
}

async function loadMore(button) {
    const offset = Number(button.dataset.offset);
    const collections = button.dataset.kind === "collections";
    const favorites = button.dataset.kind === "favorites";
    const queue = button.dataset.kind === "review";
    const path = queue ? "/api/admin/submissions" : `/api/${button.dataset.kind}`;
    const params = new URLSearchParams({offset});
    if (queue) params.set("status", queryParams.get("review") || "pending");
    const result = await api(`${path}?${params}`);
    if (!button.isConnected) return;
    const content = collections ? collectionRows(result.collections, page === "favorites")
        : favorites ? result.items.map(mediaCard).join("")
        : result.submissions.map(row => submissionCard(row, queue)).join("");
    const list = collections ? "#collection-list" : favorites ? "#favorite-list" : "#submission-list";
    main.querySelector(list).insertAdjacentHTML("beforeend", content);
    button.hidden = result.next_offset == null;
    button.dataset.offset = result.next_offset ?? "";
}

async function librarySearch() {
    const q = (queryParams.get("q") || "").trim();
    const selected = queryParams.get("mode");
    const mode = Object.hasOwn(modes, selected || "") ? selected : "hybrid";
    const labels = { hybrid:"全部结果", exact:"标题和原文", keyword:"关键词结果", semantic:"相关作品" };
    const tabLinks = Object.entries(labels).map(([key, label]) => {
        const target = new URLSearchParams(queryParams);
        target.set("mode", key);
        return `<a href="/search?${esc(target)}" ${key === mode ? 'aria-current="page"' : ""}>${label}</a>`;
    }).join("");
    main.innerHTML = heading("找作品")
        + `<div class="search-bar"><form action="/search" method="get">
        <div class="toolbar"><label class="grow">搜索作品<input name="q" value="${esc(q)}" required maxlength="240" placeholder="例如：一部探讨记忆与身份的科幻电影"></label>${submit("搜索")}</div>
        <input type="hidden" name="mode" value="${mode}">
        <details id="search-scope" class="subsection" ${queryParams.get("start") ? "open" : ""}><summary>限定到相关作品</summary>
        <div class="filters subsection"><input name="start" type="hidden" value="${esc(queryParams.get("start") || "")}">
        <input name="depth" type="hidden" value="${esc(queryParams.get("depth") || "3")}">
        <input name="relation_type" type="hidden" value="${esc(queryParams.get("relation_type") || "")}">
        <p class="loading">正在加载作品选项…</p></div></details>
        </form></div><nav class="search-tabs" aria-label="搜索结果分类">${tabLinks}</nav>
        <div id="search-results" aria-live="polite">${q ? '<p class="loading">正在查找作品…</p>' : ""}</div>`;
    const scope = document.querySelector("#search-scope");
    const filterBody = scope.querySelector(".filters");
    function loadFilters() {
        filterBody.innerHTML = graphFilters(queryParams.get("start"), queryParams.get("depth") || "3", queryParams.get("relation_type"));
        void loadItemOptions(filterBody.querySelector("[data-item-picker]"));
    }
    if (scope.open) loadFilters();
    else scope.addEventListener("toggle", loadFilters, {once: true});
    if (!q) return;
    const params = new URLSearchParams(queryParams);
    params.set("mode", mode);
    const resultView = document.querySelector("#search-results");
    function showResults({ items: matches }, note = "") {
        const rows = matches.map(item => `<article class="result search-card">
            <a aria-label="${esc(item.title)}" href="/items/${Number(item.id)}">${cover(item)}</a>
            <div><h3>${itemLink(item)}</h3><small class="print">${[types[item.item_type], item.creator, item.release_year].filter(Boolean).map(esc).join(" · ")}</small>
            <p>${esc(item.description || "暂无简介。")}</p></div></article>`).join("");
        resultView.innerHTML = panel(labels[mode], note + (rows || empty("没找到匹配作品，可以换个说法试试。")));
    }
    let finished = false;
    let keywordResults;
    const fullResults = api(`/api/search?${params}`);
    if (mode === "hybrid") {
        const preview = new URLSearchParams(params);
        preview.set("mode", "keyword");
        api(`/api/search?${preview}`).then(result => {
            keywordResults = result;
            if (!finished && result.items.length) {
                showResults(result, '<p class="notice">先显示关键词匹配，正在查找更多相关作品…</p>');
            }
        }).catch(() => {});
    }
    try {
        const result = await fullResults;
        const note = result.effective_mode !== mode ? '<p class="notice">当前展示可用的关键词结果。</p>' : "";
        showResults(result, note);
    } catch (error) {
        if (keywordResults?.items.length) {
            showResults(keywordResults, '<p class="notice">更多相关作品暂时无法加载，以下是关键词匹配。</p>');
        } else {
            resultView.innerHTML = panel(labels[mode], empty(esc(error.message)));
        }
    } finally {
        finished = true;
    }
}

async function libraryAsk() {
    const { available, local_model: localModel } = await api("/api/ask");
    main.innerHTML = heading("问问馆藏", "不知道看什么？可以问问馆藏里有没有适合你的作品。")
        + panel("你的问题", `<form class="form-grid" data-form="ask">
        <label>想了解什么？<textarea name="question" required minlength="2" maxlength="240" placeholder="馆藏里有哪些关于人工智能的作品？"></textarea></label>
        <small class="print">${localModel ? "默认使用本机 AI，问题和馆藏资料在本机处理。" : "默认显示馆藏摘要。"}</small>
        ${available ? '<label class="consent"><input type="checkbox" name="consent"> 使用 Gemini 联网回答，发送问题及匹配作品的标题、简介、创作者、年份和标签</label>' : ""}
        ${submit("提问")}</form><div class="subsection" id="answer" aria-live="polite"></div>`);
}

async function showAnswer(values) {
    const view = document.querySelector("#answer");
    view.textContent = "正在查找馆藏资料并准备回答…";
    let result;
    try {
        result = await api("/api/ask", "POST", {question:values.question, consent:values.consent === "on"});
    } catch (error) {
        view.textContent = "暂时无法获取回答，请重试。";
        throw error;
    }
    const labels = {gemini:"Gemini 回答", ollama:"本机 AI 回答", local:"馆藏摘要", catalog:"馆藏登记资料"};
    view.innerHTML = `<p class="print">${labels[result.mode]}</p>
        ${result.fallback ? '<p class="print">首选回答服务暂不可用，已切换到备用方式。</p>' : ""}
        <p class="answer-text">${esc(result.answer)}</p>`
        + (result.sources.length ? `<h3>参考作品</h3><ol>${result.sources.map(item => `<li>${itemLink(item)}</li>`).join("")}</ol>` : "");
}


const reviewNames = {pending:"待审核", returned:"已退回", approved:"已入库"};

function submissionCard(row, reviewing = false) {
    const art = row.has_image ? {...row,cover_url:`/api/submissions/${Number(row.id)}/cover`} : row;
    const source = /^https:\/\//i.test(row.source_url) ? `<a href="${esc(row.source_url)}" target="_blank" rel="noopener noreferrer">查看作品来源 ↗</a>` : "";
    const item = row.status === "approved" && row.item_id ? itemLink({id:row.item_id,title:"查看馆藏作品"}) : "";
    return `<article class="review-card"><div class="review-data">${cover(art)}<div>
        <h3>${esc(row.title)}</h3>${pill(reviewNames[row.status])}
        <p>${[types[row.item_type],row.creator,row.release_year,row.tags].filter(Boolean).map(esc).join(" · ")}</p>
        <p class="content-text">${esc(row.description)}</p>${source}
        ${row.filename ? `<p><a href="/api/submissions/${Number(row.id)}/file" download>下载作品文件 · ${esc(row.filename)}</a></p>` : ""}
        <p class="print">${esc(row.author)} · 第 ${Number(row.round)} 次提交 · ${formatDate(row.updated_at)}</p>
        ${row.note ? `<p>审核意见：${esc(row.note)}</p>` : ""}${item}</div></div>
        ${row.reviews?.length ? `<details><summary>审核记录（${row.reviews.length}）</summary><ol>${row.reviews.map(r =>
            `<li>第 ${Number(r.round)} 轮 · ${reviewNames[r.decision]} · ${esc(r.reviewer)} · ${formatDate(r.reviewed_at)}<p>${esc(r.note)}</p></li>`).join("")}</ol></details>` : ""}
        ${!reviewing && row.status === "returned" ? `<details><summary>修改并重新提交</summary>${editor(row,true)}</details>` : ""}
        ${reviewing && row.status === "pending" ? `<form class="form-grid subsection" data-form="review-work" data-id="${Number(row.id)}" data-round="${Number(row.round)}">
            <label>审核意见（退回时必填）<textarea name="note" maxlength="500"></textarea></label>
            <div class="actions"><button type="submit" class="btn-primary" value="approve">批准入库</button>
            <button type="submit" class="btn-secondary" value="return">退回修改</button></div></form>` : ""}</article>`;
}

async function submissionPage() {
    const data = await api("/api/submissions");
    main.innerHTML = heading("作品投稿","填写作品资料并提交。管理员审核通过后，作品就会出现在馆藏里。")
        + `<div class="split"><div>${panel("提交作品",editor({},true))}</div>
        <div>${panel("我的投稿", submissionList(data))}</div></div>`;
}

function submissionList({submissions, next_offset}, review = false) {
    const cards = submissions.map(row => submissionCard(row, review)).join("");
    return `<div id="submission-list">${cards || empty(review ? "当前没有这类投稿。" : "你还没有提交过作品。")}</div>`
        + moreButton(review ? "review" : "submissions", next_offset, "加载更多投稿");
}

function adminOverview(stats, queue, selected, catalog) {
    const labels = {users:"注册账号",admins:"管理员",published:"公开在架",private:"私人作品",removed:"已下架",
        favorites:"收藏记录",comments:"评论",links:"作品关联",pending_reviews:"待审核",approved:"已批准",returned:"已退回"};
    const adminLink = (values, label, active=false) => {
        const params = new URLSearchParams(queryParams);
        for (const [key,value] of Object.entries(values)) params.set(key,value);
        return `<a href="/admin?${esc(params)}" ${active ? 'aria-current="page"' : ""}>${label}</a>`;
    };
    const tabs = Object.entries(reviewNames).map(([key,label])=>adminLink({review:key},label,key===selected)).join("");
    const records = catalog.items.map(row=>`<tr><td><details><summary>${esc(row.title)}</summary><p>${esc(row.description)}</p></details></td>
        <td>${esc(types[row.item_type])}</td><td>${esc(row.maintainer)}</td><td>${row.deleted_at ? "已下架" : row.is_public ? "公开" : "私人"}</td></tr>`).join("");
    return panel("全库概览", `<div class="tile-grid">${Object.entries(labels).map(([k,v])=>metric(v,stats[k])).join("")}</div>`)
        + panel("投稿审核", `<nav class="search-tabs" aria-label="审核状态">${tabs}</nav>` +
            submissionList(queue, true))
        + panel("全库作品", `<form class="toolbar" method="get" action="/admin"><input type="hidden" name="review" value="${esc(selected)}">
            <label>按标题查找<input name="q" value="${esc(queryParams.get("q") || "")}" maxlength="200"></label>${submit("查找")}</form>
            <p>共 ${catalog.total} 部</p>${records ? `<div class="table-wrap"><table><thead><tr><th>作品</th><th>类别</th><th>维护人</th><th>状态</th></tr></thead><tbody>${records}</tbody></table></div>` : empty("没有匹配的作品。")}
            <nav class="search-tabs">${catalog.page>1 ? adminLink({page:catalog.page-1},"上一页") : ""}第 ${catalog.page} / ${catalog.pages} 页
            ${catalog.page<catalog.pages ? adminLink({page:catalog.page+1},"下一页") : ""}</nav>`);
}
