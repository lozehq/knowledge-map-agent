from pydantic import BaseModel
from typing import Optional

class LoginRequest(BaseModel):
    user: str
    password: str

class LoginResponse(BaseModel):
    ok: bool
    user: Optional[str] = None
    role: Optional[str] = None
    token: Optional[str] = None
    error: Optional[str] = None

class TokenData(BaseModel):
    user_id: int
    username: str
    role: str
