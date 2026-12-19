-- 工作台将同一学生、同一作业的多次辅导连接到原有只读回放。
CREATE TABLE IF NOT EXISTS programming_dialogue (
    run_id TEXT PRIMARY KEY REFERENCES programming_replay(run_id),
    session_id TEXT NOT NULL,
    turn INTEGER NOT NULL CHECK (turn BETWEEN 1 AND 12),
    focus TEXT NOT NULL,
    mode TEXT NOT NULL,
    UNIQUE(session_id, turn)
);
