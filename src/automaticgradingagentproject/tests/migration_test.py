import sqlite3
from pathlib import Path

import bcrypt
import pytest
from alembic import command
from alembic.config import Config

REPO_ROOT = Path(__file__).resolve().parents[3]
OLD_REV = "c3f5d8e1a7b2"


def _config(db_path: Path) -> Config:
    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO_ROOT / "alembic"))
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_path}")
    return cfg


def _tables(con: sqlite3.Connection) -> set[str]:
    return {
        row[0]
        for row in con.execute(
            "select name from sqlite_master where type='table'"
        )
    }


def _columns(con: sqlite3.Connection, table: str) -> list[str]:
    return [row[1] for row in con.execute(f"pragma table_info({table})")]


def test_migration_splits_user_and_preserves_data(tmp_path):
    db_path = tmp_path / "migration.db"
    cfg = _config(db_path)

    command.upgrade(cfg, OLD_REV)

    con = sqlite3.connect(db_path)
    con.executescript(
        """
        INSERT INTO user (name, user_id, created_at)
        VALUES ('admin', '1', '2026-01-01 00:00:00');
        INSERT INTO user (name, user_id, created_at)
        VALUES ('张三', '2504310001', '2026-01-01 00:00:00');
        INSERT INTO user (name, user_id, created_at)
        VALUES ('李四', '2504310002', '2026-01-01 00:00:00');

        INSERT INTO document
            (id, word_doc, file_name, content_hash, user_id, topic_id)
        VALUES (1, 'd1.docx', 'r.docx', 'h1', '2504310001', 1);
        INSERT INTO document
            (id, word_doc, file_name, content_hash, user_id, topic_id)
        VALUES (2, 'ghost.docx', 'g.docx', 'h2', 'ghost', 1);
        INSERT INTO source_code
            (id, source_code, file_name, content_hash, user_id, topic_id)
        VALUES (1, 'c1.cpp', 'm.cpp', 'ch1', '2504310001', 1);
        INSERT INTO llm_comment
            (id, student_name, student_id, document_id, code_id,
             topic_id, comment)
        VALUES (1, '张三', '2504310001', 1, 1, 1, '');
        """
    )
    con.commit()
    con.close()

    command.upgrade(cfg, "head")

    con = sqlite3.connect(db_path)
    tables = _tables(con)
    assert "user" not in tables
    assert {"teacher", "student"} <= tables

    teachers = con.execute(
        "select id, name, password_hash from teacher"
    ).fetchall()
    assert len(teachers) == 1
    teacher_id, teacher_name, password_hash = teachers[0]
    assert teacher_name == "admin"
    assert password_hash.startswith("$2b$")
    assert bcrypt.checkpw(b"1", password_hash.encode("utf-8"))

    students = con.execute(
        "select student_id, name, teacher_id from student order by student_id"
    ).fetchall()
    assert students == [
        ("2504310001", "张三", teacher_id),
        ("2504310002", "李四", teacher_id),
    ]

    assert "student_id" in _columns(con, "document")
    assert "user_id" not in _columns(con, "document")
    assert "student_id" in _columns(con, "source_code")
    assert "user_id" not in _columns(con, "source_code")
    assert con.execute(
        "select student_id from document where id=1"
    ).fetchone()[0] == "2504310001"
    # 旧库里没有档案的孤儿文档保留，不会被静默删除
    assert con.execute(
        "select student_id from document where id=2"
    ).fetchone()[0] == "ghost"
    assert con.execute("select count(*) from llm_comment").fetchone()[0] == 1

    assert "import_issue" in tables
    assert "source" in _columns(con, "student")
    assert all(
        row[0] == "manual"
        for row in con.execute("select source from student")
    )
    indexes = {
        row[1] for row in con.execute("pragma index_list('import_issue')")
    }
    assert "uq_issue" in indexes
    con.execute(
        "insert into import_issue "
        "(teacher_id, topic_id, category, reason, source_name, dedupe_key, message) "
        "values (?, 1, 'A', 'missing_report', 'x.zip', '2504310001', 'msg')",
        (teacher_id,),
    )
    with pytest.raises(sqlite3.IntegrityError):
        con.execute(
            "insert into import_issue "
            "(teacher_id, topic_id, category, reason, source_name, dedupe_key, message) "
            "values (?, 1, 'A', 'missing_report', 'x.zip', '2504310001', 'msg')",
            (teacher_id,),
        )
    con.rollback()
    con.close()

    command.downgrade(cfg, OLD_REV)

    con = sqlite3.connect(db_path)
    tables = _tables(con)
    assert "user" in tables
    assert "teacher" not in tables
    assert "student" not in tables
    assert "import_issue" not in tables

    # downgrade 是 best-effort：admin 的 user_id 是哈希，学生按原学号恢复。
    users = con.execute("select name, user_id from user order by name").fetchall()
    assert len(users) == 3
    assert ("张三", "2504310001") in users
    assert ("李四", "2504310002") in users
    assert "user_id" in _columns(con, "document")
    assert "student_id" not in _columns(con, "document")
    con.close()


def test_import_issue_migration_downgrade(tmp_path):
    db_path = tmp_path / "downgrade.db"
    cfg = _config(db_path)

    command.upgrade(cfg, "head")

    con = sqlite3.connect(db_path)
    assert "import_issue" in _tables(con)
    assert "source" in _columns(con, "student")
    con.close()

    command.downgrade(cfg, "d7c1a4b9e2f3")

    con = sqlite3.connect(db_path)
    assert "import_issue" not in _tables(con)
    assert "source" not in _columns(con, "student")
    con.close()


def test_is_placeholder_migration_backfills_missing_source(tmp_path):
    """迁移回填：关联过 missing_source 导入问题的 code 行标记为占位。"""
    db_path = tmp_path / "placeholder.db"
    cfg = _config(db_path)

    # 升到 f1a2b3c4d5e6 的上一个版本，造历史数据，再升到 head。
    command.upgrade(cfg, "b1e4d6f8a2c3")

    con = sqlite3.connect(db_path)
    con.executescript(
        """
        INSERT INTO teacher (id, name, password_hash) VALUES (1, '老师', 'hash');
        INSERT INTO student (id, student_id, name, teacher_id, source)
            VALUES (1, '2504310001', '张三', 1, 'batch');
        INSERT INTO student (id, student_id, name, teacher_id, source)
            VALUES (2, '2504310002', '李四', 1, 'batch');
        -- topic 表已有 initial migration 的 seed 行，取一个不冲突的 id。
        INSERT INTO topic (id, name, total_score) VALUES (99, 't1', 100);
        INSERT INTO document (id, word_doc, file_name, content_hash, student_id, topic_id)
            VALUES (1, 'd1.docx', 'r.docx', 'h1', '2504310001', 99);
        INSERT INTO document (id, word_doc, file_name, content_hash, student_id, topic_id)
            VALUES (2, 'd2.docx', 'r2.docx', 'h2', '2504310002', 99);
        -- code 行 1：张三关联过 missing_source issue，应回填为占位
        INSERT INTO source_code (id, source_code, file_name, content_hash, student_id, topic_id)
            VALUES (1, 'empty.cpp', 'e.cpp', 'ch1', '2504310001', 99);
        -- code 行 2：李四没有 missing_source issue，应保持 False
        INSERT INTO source_code (id, source_code, file_name, content_hash, student_id, topic_id)
            VALUES (2, 'real.cpp', 'r.cpp', 'ch2', '2504310002', 99);
        INSERT INTO llm_comment (id, student_name, student_id, document_id, code_id, topic_id, comment)
            VALUES (1, '张三', '2504310001', 1, 1, 99, '');
        INSERT INTO llm_comment (id, student_name, student_id, document_id, code_id, topic_id, comment)
            VALUES (2, '李四', '2504310002', 2, 2, 99, '');
        INSERT INTO import_issue
            (teacher_id, topic_id, category, reason, student_id, source_name, dedupe_key, message)
            VALUES (1, 99, 'B', 'missing_source', '2504310001', 'x.zip', '2504310001', '未交源码');
        """
    )
    con.commit()
    con.close()

    command.upgrade(cfg, "head")

    con = sqlite3.connect(db_path)
    # 新列存在
    assert "is_placeholder" in _columns(con, "source_code")
    # 关联 missing_source 的 code 行回填为占位
    row1 = con.execute(
        "select is_placeholder from source_code where id=1"
    ).fetchone()
    row2 = con.execute(
        "select is_placeholder from source_code where id=2"
    ).fetchone()
    assert row1[0] == 1
    assert row2[0] == 0
    con.close()

    # downgrade 能删列
    command.downgrade(cfg, "b1e4d6f8a2c3")
    con = sqlite3.connect(db_path)
    assert "is_placeholder" not in _columns(con, "source_code")
    con.close()
