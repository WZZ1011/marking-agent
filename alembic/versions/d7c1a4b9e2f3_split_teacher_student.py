"""split user into teacher and student

Revision ID: d7c1a4b9e2f3
Revises: c3f5d8e1a7b2
Create Date: 2026-11-26 12:00:00.000000

把旧 ``user`` 表拆成 ``teacher`` / ``student``：

- 旧 ``user.user_id`` 实际是明文密码。``user_id`` 属于 ``{"1","2","3"}`` 的行
  迁为 teacher，并把明文转成 bcrypt 哈希；其余行迁为 student 档案。
- student 的 teacher_id 指向第一个（id 最小的）老师；没有可识别的老师时为 NULL，
  待后续上传时由老师认领。
- ``document.user_id`` / ``source_code.user_id`` 改名为 ``student_id``。

downgrade 是 best-effort：明文密码无法恢复，只能把 bcrypt 哈希写回
``user.user_id``，旧版登录会失效；同名老师/学生在旧表中只能保留一行。
"""
from typing import Sequence, Union

import bcrypt
import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "d7c1a4b9e2f3"
down_revision: Union[str, Sequence[str], None] = "c3f5d8e1a7b2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# 旧白名单账号；这些 user_id 被当作老师密码。
_TEACHER_PASSWORDS = {"1", "2", "3"}


def _upgrade_submission_column(table: str, old_indexes: list[str],
                               new_index: str, new_composite: str) -> None:
    for index in old_indexes:
        op.drop_index(index, table_name=table)
    op.execute(f"ALTER TABLE {table} RENAME COLUMN user_id TO student_id")
    op.create_index(new_index, table, ["student_id"], unique=False)
    op.create_index(new_composite, table, ["student_id", "topic_id"], unique=False)


def _downgrade_submission_column(table: str, old_indexes: list[str],
                                 new_index: str, new_composite: str) -> None:
    op.drop_index(new_index, table_name=table)
    op.drop_index(new_composite, table_name=table)
    op.execute(f"ALTER TABLE {table} RENAME COLUMN student_id TO user_id")
    for index in old_indexes:
        columns = ["user_id", "topic_id"] if index.startswith("idx_") else ["user_id"]
        op.create_index(index, table, columns, unique=False)


def upgrade() -> None:
    conn = op.get_bind()

    op.create_table(
        "teacher",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("password_hash", sa.String(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=True,
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("name"),
    )

    rows = conn.execute(
        sa.text("SELECT id, name, user_id, created_at FROM user ORDER BY id")
    ).mappings().all()

    teacher_ids: dict[int, int] = {}
    for row in rows:
        if row["user_id"] not in _TEACHER_PASSWORDS:
            continue
        password_hash = bcrypt.hashpw(
            str(row["user_id"]).encode("utf-8"), bcrypt.gensalt()
        ).decode("utf-8")
        result = conn.execute(
            sa.text(
                "INSERT INTO teacher (name, password_hash, created_at) "
                "VALUES (:name, :password_hash, :created_at)"
            ),
            {
                "name": row["name"],
                "password_hash": password_hash,
                "created_at": row["created_at"],
            },
        )
        teacher_ids[row["id"]] = result.lastrowid

    default_teacher_id = teacher_ids[min(teacher_ids)] if teacher_ids else None

    op.create_table(
        "student",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("student_id", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("teacher_id", sa.Integer(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=True,
        ),
        sa.ForeignKeyConstraint(["teacher_id"], ["teacher.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("student_id"),
    )
    op.create_index("ix_student_teacher_id", "student", ["teacher_id"], unique=False)

    for row in rows:
        if row["user_id"] in _TEACHER_PASSWORDS:
            continue
        conn.execute(
            sa.text(
                "INSERT INTO student (student_id, name, teacher_id, created_at) "
                "VALUES (:student_id, :name, :teacher_id, :created_at)"
            ),
            {
                "student_id": row["user_id"],
                "name": row["name"],
                "teacher_id": default_teacher_id,
                "created_at": row["created_at"],
            },
        )

    op.drop_table("user")

    _upgrade_submission_column(
        "document",
        ["ix_document_user_id", "idx_document_user_topic"],
        "ix_document_student_id",
        "idx_document_student_topic",
    )
    _upgrade_submission_column(
        "source_code",
        ["ix_source_code_user_id", "idx_code_user_topic"],
        "ix_source_code_student_id",
        "idx_code_student_topic",
    )


def downgrade() -> None:
    conn = op.get_bind()

    op.create_table(
        "user",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("user_id", sa.String(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
            nullable=True,
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("name"),
        sa.UniqueConstraint("user_id"),
    )

    teachers = conn.execute(
        sa.text("SELECT name, password_hash, created_at FROM teacher ORDER BY id")
    ).mappings().all()
    for row in teachers:
        conn.execute(
            sa.text(
                "INSERT OR IGNORE INTO user (name, user_id, created_at) "
                "VALUES (:name, :user_id, :created_at)"
            ),
            {
                "name": row["name"],
                "user_id": row["password_hash"],
                "created_at": row["created_at"],
            },
        )

    students = conn.execute(
        sa.text("SELECT student_id, name, created_at FROM student ORDER BY id")
    ).mappings().all()
    for row in students:
        conn.execute(
            sa.text(
                "INSERT OR IGNORE INTO user (name, user_id, created_at) "
                "VALUES (:name, :user_id, :created_at)"
            ),
            {
                "name": row["name"],
                "user_id": row["student_id"],
                "created_at": row["created_at"],
            },
        )

    op.drop_index("ix_student_teacher_id", table_name="student")
    op.drop_table("student")
    op.drop_table("teacher")

    _downgrade_submission_column(
        "document",
        ["ix_document_user_id", "idx_document_user_topic"],
        "ix_document_student_id",
        "idx_document_student_topic",
    )
    _downgrade_submission_column(
        "source_code",
        ["ix_source_code_user_id", "idx_code_user_topic"],
        "ix_source_code_student_id",
        "idx_code_student_topic",
    )
