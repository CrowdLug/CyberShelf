CREATE INDEX IF NOT EXISTS idx_items_recent ON items(owner_id, updated_at DESC, id DESC) WHERE deleted_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_items_hot ON items(owner_id, view_count DESC, id ASC) WHERE deleted_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_items_type ON items(owner_id, item_type, id) WHERE deleted_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_links_cover ON links(owner_id, from_item_id, relation_type, to_item_id);
CREATE INDEX IF NOT EXISTS idx_links_target ON links(owner_id, to_item_id);
CREATE INDEX IF NOT EXISTS idx_sync_queue ON sync_jobs(status, next_run_at, id);
CREATE INDEX IF NOT EXISTS idx_sync_claims ON sync_jobs(status, claimed_at);
CREATE INDEX IF NOT EXISTS idx_activity_user_time ON activity_logs(user_id, created_at DESC);
