from datetime import UTC, datetime, timedelta

import bcrypt
from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from jose import JWTError, jwt
from sqlalchemy.orm import Session

from automaticgradingagentproject.models.teacher import Teacher

from .database import get_db

SECRET_KEY = "dmperetadgagadfdag" #先写死硬编码
ALGORITHM = "HS256" 
ACCESS_TOKEN_EXPIRE_MINUTES = 300

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/teacher/login")

def hash_password(password: str) -> str:
     # 将密码编码为 utf-8，bcrypt 需要字节串
    password_bytes = password.encode('utf-8')
    # 生成盐并哈希
    hashed = bcrypt.hashpw(password_bytes, bcrypt.gensalt())
    # 返回字符串形式，方便存储
    return hashed.decode('utf-8')


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """验证明文密码是否与哈希匹配；非法哈希按验证失败处理。"""
    try:
        plain_bytes = plain_password.encode('utf-8')
        hashed_bytes = hashed_password.encode('utf-8')
        return bcrypt.checkpw(plain_bytes, hashed_bytes)
    except ValueError:
        return False

def create_access_token(data: dict) -> str:
    to_encode = data.copy()
    expire = datetime.now(UTC) + timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    to_encode.update({"exp": expire})
    return jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)


def get_current_teacher(
    token: str = Depends(oauth2_scheme), db:Session=Depends(get_db)) -> Teacher:
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="无效的凭证",
        headers={"WWW-Authenticate": "Bearer"},
    )
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        username: str = payload.get("sub") # pyright: ignore[reportAssignmentType]
        if username is None:
            raise credentials_exception
    except JWTError:
        raise credentials_exception

    teacher = db.query(Teacher).filter(Teacher.name == username).first()
    if teacher is None:
        raise credentials_exception
    return teacher

