from datetime import datetime
from pydantic import BaseModel, ConfigDict, Field


class Login(BaseModel):
    password: str
    username: str | None = Field(default=None, max_length=40)


class UserRegister(BaseModel):
    username: str = Field(min_length=3, max_length=40)
    # E-mail artıq tələb olunmur ( köhnə müştərilərlə uyğunluq üçün optional qalır).
    email: str | None = Field(default=None, max_length=120)
    password: str = Field(min_length=8, max_length=100)
    full_name: str = Field(default="", max_length=80)
    plate: str | None = Field(default=None, max_length=20)


class VerifyEmailIn(BaseModel):
    email: str = Field(min_length=5, max_length=120)
    code: str = Field(min_length=6, max_length=6)


class ResendCodeIn(BaseModel):
    email: str = Field(min_length=5, max_length=120)


class UserLogin(BaseModel):
    username: str = Field(min_length=3, max_length=120)
    password: str = Field(min_length=1, max_length=100)


class UserUpdate(BaseModel):
    full_name: str = Field(default="", max_length=80)
    plate: str | None = Field(default=None, max_length=20)


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    username: str
    email: str | None = None
    full_name: str
    plate: str | None = None


class SpotIn(BaseModel):
    number: str = Field(min_length=1, max_length=20)
    zone: str = Field(default="A", max_length=20)
    is_active: bool = True


class SpotOut(SpotIn):
    model_config = ConfigDict(from_attributes=True)
    id: int
    status: str = "free"


class EntryIn(BaseModel):
    plate: str = Field(min_length=3, max_length=20)
    spot_id: int


class ExitIn(BaseModel):
    plate: str = Field(min_length=3, max_length=20)


class SessionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    plate: str
    spot_id: int
    spot_number: str | None = None
    entry_time: datetime
    exit_time: datetime | None
    fee: float | None


class ReservationIn(BaseModel):
    plate: str = Field(min_length=3, max_length=20)
    spot_id: int
    start_time: datetime
    end_time: datetime


class ReservationOut(ReservationIn):
    model_config = ConfigDict(from_attributes=True)
    id: int
    spot_number: str | None = None
    user_id: int | None = None


class TariffIn(BaseModel):
    price_per_hour: float = Field(ge=0)
    free_minutes: int = Field(ge=0)


class ChangePasswordIn(BaseModel):
    current_password: str = Field(min_length=1, max_length=100)
    new_password: str = Field(min_length=8, max_length=100)


class AdminResetPasswordIn(BaseModel):
    new_password: str = Field(min_length=8, max_length=100)


class UserActiveIn(BaseModel):
    is_active: bool


class PlateIn(BaseModel):
    plate: str = Field(min_length=1, max_length=20)


class AdminAccountIn(BaseModel):
    username: str = Field(min_length=3, max_length=40)
    password: str = Field(min_length=8, max_length=100)


class SubscriptionIn(BaseModel):
    user_id: int | None = None
    username: str | None = Field(default=None, max_length=40)
    plate: str = Field(min_length=1, max_length=20)
    days: int = Field(default=30, ge=1, le=3650)
    price: float = Field(default=0, ge=0)


class WaitlistIn(BaseModel):
    plate: str = Field(min_length=1, max_length=20)
    zone: str | None = Field(default=None, max_length=20)


class BlacklistIn(BaseModel):
    plate: str = Field(min_length=1, max_length=20)
    reason: str = Field(default="", max_length=200)


class PaymentIn(BaseModel):
    session_id: int | None = None
    user_id: int | None = None
    amount: float = Field(gt=0)
    method: str = Field(default="cash", max_length=30)
    note: str = Field(default="", max_length=200)


class ExtendReservationIn(BaseModel):
    end_time: datetime


class BarrierIn(BaseModel):
    plate: str = Field(min_length=1, max_length=20)
    spot_id: int | None = None
    action: str = Field(default="entry", max_length=20)


class CameraRecognizeIn(BaseModel):
    plate: str = Field(min_length=1, max_length=20)
