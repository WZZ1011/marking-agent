from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from automaticgradingagentproject.api.agentapi import agent_router
from automaticgradingagentproject.api.markingapi import marking_router
from automaticgradingagentproject.api.teacherapi import teacher_router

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
)
