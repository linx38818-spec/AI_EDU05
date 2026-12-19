-- 仅保存虚构开发会话的展示快照。与掌握度、计分和通用事件接口分离。
CREATE TABLE IF NOT EXISTS programming_replay (
    run_id TEXT PRIMARY KEY,
    student_id INTEGER NOT NULL REFERENCES student(id),
    klass TEXT NOT NULL,
    assignment_id TEXT NOT NULL,
    agent TEXT NOT NULL CHECK (agent IN ('deterministic', 'react')),
    source TEXT NOT NULL,
    steps TEXT NOT NULL,
    outcome TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_programming_replay_class ON programming_replay(klass, created_at);
