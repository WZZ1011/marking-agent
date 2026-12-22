from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from automaticgradingagentproject.api.agentapi import agent_router
from automaticgradingagentproject.api.markingapi import marking_router
from automaticgradingagentproject.api.teacherapi import teacher_router
from automaticgradingagentproject.core.log_config import (
    AccessLogMiddleware,
    RequestIdMiddleware,
    setup_logging,
)

setup_logging()

app=FastAPI()
app.include_router(teacher_router)
app.include_router(marking_router)
app.include_router(agent_router)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173"],  # 前端地址
    allow_credentials=True,
    allow_methods=["*"],    # 允许所有方法，包括 OPTIONS
    allow_headers=["*"],    # 允许所有头
    expose_headers=["X-Request-ID"],
)

# 后添加的中间件在外层：RequestId 包裹 AccessLog，保证访问日志能读到 request_id；
# AccessLog 在 CORS 外层，预检与被 CORS 拒绝的响应也会记录。
app.add_middleware(AccessLogMiddleware)
app.add_middleware(RequestIdMiddleware)
