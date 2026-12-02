-- 全文索引、完整性触发器与巡检视图（由 backend/database.py 在建表后执行）
-- 可重复执行：全部使用 IF NOT EXISTS。

-- FTS5 外部内容表：索引载荷是 items.search_tokens，正文不再重复存储一份。
-- 旧库的 item_fts（content-full，含 title/description 副本）由 initialize() 重建。
CREATE VIRTUAL TABLE IF NOT EXISTS item_fts USING fts5(
    search_tokens, content='items', content_rowid='id', tokenize='unicode61'
);

-- 索引与正文由触发器保持一致，应用层不再手工维护 item_fts。
CREATE TRIGGER IF NOT EXISTS items_fts_ai AFTER INSERT ON items BEGIN
    INSERT INTO item_fts(rowid, search_tokens) VALUES (new.id, new.search_tokens);
END;

CREATE TRIGGER IF NOT EXISTS items_fts_ad AFTER DELETE ON items BEGIN
    INSERT INTO item_fts(item_fts, rowid, search_tokens) VALUES ('delete', old.id, old.search_tokens);
END;

CREATE TRIGGER IF NOT EXISTS items_fts_au AFTER UPDATE OF search_tokens ON items BEGIN
    INSERT INTO item_fts(item_fts, rowid, search_tokens) VALUES ('delete', old.id, old.search_tokens);
    INSERT INTO item_fts(rowid, search_tokens) VALUES (new.id, new.search_tokens);
END;

-- 时间戳单调性。SQLite 无法给已有表追加 CHECK，因此用触发器统一约束新库与迁移库。
CREATE TRIGGER IF NOT EXISTS items_timestamps_ai BEFORE INSERT ON items
WHEN new.updated_at < new.created_at BEGIN
    SELECT RAISE(ABORT, 'updated_at 不能早于 created_at');
END;

CREATE TRIGGER IF NOT EXISTS items_timestamps_au BEFORE UPDATE ON items
WHEN new.updated_at < new.created_at BEGIN
    SELECT RAISE(ABORT, 'updated_at 不能早于 created_at');
END;

-- 检索与列表共用的可见性视图。
CREATE TRIGGER IF NOT EXISTS links_public_ai BEFORE INSERT ON links
WHEN EXISTS (SELECT 1 FROM items a JOIN items b ON b.id=new.to_item_id
    WHERE a.id=new.from_item_id AND a.owner_id<>b.owner_id AND
    (a.is_public=0 OR b.is_public=0 OR a.deleted_at IS NOT NULL OR b.deleted_at IS NOT NULL))
BEGIN
    SELECT RAISE(ABORT, '跨作者关联需要两部公开在架作品');
END;

CREATE TRIGGER IF NOT EXISTS links_public_au BEFORE UPDATE OF from_item_id,to_item_id ON links
WHEN EXISTS (SELECT 1 FROM items a JOIN items b ON b.id=new.to_item_id
    WHERE a.id=new.from_item_id AND a.owner_id<>b.owner_id AND
    (a.is_public=0 OR b.is_public=0 OR a.deleted_at IS NOT NULL OR b.deleted_at IS NOT NULL))
BEGIN
    SELECT RAISE(ABORT, '跨作者关联需要两部公开在架作品');
END;

CREATE VIEW IF NOT EXISTS v_item_public AS
SELECT id, owner_id, title, item_type, creator, release_year, tags, cover_url, version, view_count, created_at, updated_at
FROM items
WHERE deleted_at IS NULL AND is_public = 1;

-- 跨表不变量巡检：任何一行都代表一处需要修复的脏数据。
CREATE VIEW IF NOT EXISTS v_anomaly AS
SELECT 'approved_submission_without_item' AS check_name, s.id AS row_id
    FROM submissions s
    WHERE s.status = 'approved'
      AND (s.item_id IS NULL OR NOT EXISTS (SELECT 1 FROM items i WHERE i.id = s.item_id))
UNION ALL
SELECT 'item_updated_before_created', i.id FROM items i WHERE i.updated_at < i.created_at
UNION ALL
SELECT 'item_missing_search_tokens', i.id FROM items i
    WHERE i.deleted_at IS NULL AND trim(i.search_tokens) = '' AND trim(i.title) <> ''
UNION ALL
SELECT 'link_endpoint_missing_or_origin_owner_mismatch', l.id FROM links l
    WHERE NOT EXISTS (SELECT 1 FROM items a WHERE a.id = l.from_item_id AND a.owner_id = l.owner_id)
       OR NOT EXISTS (SELECT 1 FROM items b WHERE b.id = l.to_item_id)
UNION ALL
SELECT 'collection_item_owner_mismatch', ci.collection_id FROM collection_items ci
    WHERE NOT EXISTS (SELECT 1 FROM collections c WHERE c.id = ci.collection_id AND c.owner_id = ci.owner_id)
UNION ALL
SELECT 'favorite_without_item', f.item_id FROM favorites f
    WHERE NOT EXISTS (SELECT 1 FROM items i WHERE i.id = f.item_id)
UNION ALL
SELECT 'comment_without_item', c.id FROM comments c
    WHERE NOT EXISTS (SELECT 1 FROM items i WHERE i.id = c.item_id)
UNION ALL
SELECT 'revision_without_item', r.item_id FROM item_revisions r
    WHERE NOT EXISTS (SELECT 1 FROM items i WHERE i.id = r.item_id)
UNION ALL
SELECT 'view_count_below_logged_views', i.id FROM items i
    WHERE i.view_count < (SELECT count(*) FROM activity_logs a WHERE a.item_id = i.id AND a.action = 'view');
