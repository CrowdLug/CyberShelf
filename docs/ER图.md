# CyberShelf 数据库 E-R 图

下图对应 SQLite v6 的 13 张业务关系表。实体框列出主键、外键和主要业务字段。

```mermaid
erDiagram
    direction LR

    USERS ||..o{ ITEMS : owns
    USERS ||..o{ COLLECTIONS : owns
    USERS ||..o{ LINKS : owns_source
    USERS ||..o{ ACTIVITY_LOGS : performs
    USERS ||--o{ FAVORITES : saves
    USERS ||..o{ COMMENTS : writes
    USERS ||..o{ SUBMISSIONS : submits
    USERS |o..o{ SUBMISSIONS : reviews
    USERS ||..o{ SUBMISSION_REVIEWS : decides

    COLLECTIONS ||--o{ COLLECTION_ITEMS : contains
    ITEMS ||--o{ COLLECTION_ITEMS : appears_in
    ITEMS ||..o{ LINKS : source
    ITEMS ||..o{ LINKS : destination
    ITEMS ||..o{ ITEM_REVISIONS : has_versions
    ITEMS ||..o{ SYNC_JOBS : schedules
    ITEMS |o..o{ ACTIVITY_LOGS : relates_to
    ITEMS ||--o{ FAVORITES : receives
    ITEMS ||..o{ COMMENTS : receives
    SUBMISSIONS |o..o| ITEMS : publishes
    SUBMISSIONS ||--o| SUBMISSION_FILES : attaches
    SUBMISSIONS ||--o{ SUBMISSION_REVIEWS : records

    USERS {
        integer id PK
        text username UK
        text password_hash
        integer is_admin
    }
    ITEMS {
        integer id PK
        integer owner_id FK
        text title
        text item_type
        integer version
        integer is_public
        text search_tokens "FTS5 索引载荷，由触发器维护"
        integer deleted_at
    }
    COLLECTIONS {
        integer id PK
        integer owner_id FK
        text name
    }
    COLLECTION_ITEMS {
        integer collection_id PK, FK
        integer item_id PK, FK
        integer owner_id FK
        integer added_at
    }
    LINKS {
        integer id PK
        integer owner_id FK
        integer from_item_id FK
        integer to_item_id FK
        text relation_type
    }
    ITEM_REVISIONS {
        integer id PK
        integer item_id FK
        integer version
        text operation
    }
    SYNC_JOBS {
        integer id PK
        integer item_id FK
        integer target_version
        text operation
        text status
    }
    ACTIVITY_LOGS {
        integer id PK
        integer user_id FK
        integer item_id FK "可空"
        text action
        integer created_at
    }
    FAVORITES {
        integer user_id PK, FK
        integer item_id PK, FK
        integer created_at
    }
    COMMENTS {
        integer id PK
        integer item_id FK
        integer user_id FK
        text body
        integer created_at
    }
    SUBMISSIONS {
        integer id PK
        integer author_id FK
        integer reviewer_id FK "可空"
        integer item_id FK, UK "批准后绑定作品"
        text status
        integer round
    }
    SUBMISSION_FILES {
        integer submission_id PK, FK
        text filename
        text mime
        blob content
    }
    SUBMISSION_REVIEWS {
        integer submission_id PK, FK
        integer round PK
        text decision
        integer reviewer_id FK
        text note
        integer reviewed_at
    }
```

- **收藏与分组**　`favorites` 记录用户收藏了哪些作品，`collection_items` 记录某个分组收录了哪些作品。`collection_items` 的 `(owner_id, collection_id)` 复合外键保证记录属于分组所有者，`item_id` 可引用其他用户发布的作品。
- **作品关联**　起点通过 `(owner_id, from_item_id)` 复合外键匹配作品归属。终点可引用其他作者的作品。建立跨作者关联时要求两端公开在架，实际操作者记入操作日志。读图时逐跳按当前读者权限筛选作品。
- **投稿审核**　每份投稿可以按轮次保存多条审核决定，每轮最多一条。每份投稿最多带一个附件，同一作品最多对应一份已批准投稿。
- **检索与缓存**　SQLite 的 FTS5 虚拟表 `item_fts` 通过 `rowid` 与作品 ID 对齐，索引载荷取自 `items.search_tokens`。Chroma 向量与 Redis 热榜是可重建的数据。
- **触发器与视图**　七条触发器维护全文索引、时间戳和跨作者关联约束，两个视图提供公开作品筛选与跨表巡检。[search_index.sql](../backend/db/search_index.sql)

[建表 SQL](../backend/db/schema.sql) · [数据库迁移](../backend/database.py) · [早期八表 SVG](er-diagram.svg)
