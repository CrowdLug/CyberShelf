-- 显式索引：每一条都对应 backend 里真实出现的查询形态，改动前请先用 EXPLAIN QUERY PLAN 复核。
CREATE INDEX IF NOT EXISTS idx_items_recent ON items(owner_id, updated_at DESC, id DESC) WHERE deleted_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_items_hot ON items(owner_id, view_count DESC, id ASC) WHERE deleted_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_items_type ON items(owner_id, item_type, id) WHERE deleted_at IS NULL;
-- 公开馆藏按更新时间取首页：让 (owner_id OR is_public) 的查询能拆成两段索引扫描。
CREATE INDEX IF NOT EXISTS idx_items_public_recent ON items(updated_at DESC, id DESC) WHERE deleted_at IS NULL AND is_public = 1;
CREATE INDEX IF NOT EXISTS idx_items_created ON items(owner_id, created_at DESC, id DESC) WHERE deleted_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_items_public_created ON items(created_at DESC, id DESC) WHERE deleted_at IS NULL AND is_public = 1;
CREATE INDEX IF NOT EXISTS idx_links_cover ON links(owner_id, from_item_id, relation_type, to_item_id);
CREATE INDEX IF NOT EXISTS idx_links_target ON links(owner_id, to_item_id);
CREATE INDEX IF NOT EXISTS idx_sync_queue ON sync_jobs(status, next_run_at, id);
CREATE INDEX IF NOT EXISTS idx_sync_claims ON sync_jobs(status, claimed_at);
CREATE INDEX IF NOT EXISTS idx_activity_user_time ON activity_logs(user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_view_recent ON activity_logs(item_id, user_id, created_at DESC) WHERE action='view';
CREATE INDEX IF NOT EXISTS idx_favorites_item ON favorites(item_id, created_at);
CREATE INDEX IF NOT EXISTS idx_comments_item ON comments(item_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_submissions_queue ON submissions(status, updated_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_submissions_author ON submissions(author_id, updated_at DESC, id DESC);
