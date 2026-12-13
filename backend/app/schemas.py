"""Pydantic request/response schemas (validation & docs only, no ORM)."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field

Tag = str
TournamentFormat = Literal["single_elim", "double_elim", "round_robin"]
TournamentStatus = Literal["draft", "registration", "ongoing", "finished", "cancelled"]
MatchStatus = Literal["scheduled", "live", "pending_review", "finished", "cancelled"]
TicketCategory = Literal["cheating", "conduct", "bug", "other"]
TicketStatus = Literal["open", "in_progress", "resolved", "rejected"]
TicketPriority = Literal["low", "normal", "high"]
MemberRole = Literal["captain", "player", "coach"]
EntityType = Literal["player", "team", "match", "tournament"]


class ORMModel(BaseModel):
    model_config = ConfigDict(from_attributes=True, extra="ignore")


class Message(ORMModel):
    message: str


class PageMeta(ORMModel):
    total: int
    limit: int
    offset: int


# --------------------------------------------------------------------------
# Auth & users
# --------------------------------------------------------------------------
class RoleOut(ORMModel):
    role_id: int
    code: str
    name: str


class PlayerBrief(ORMModel):
    player_id: int
    nickname: str
    country: str | None = None
    is_banned: bool | None = None


class UserOut(ORMModel):
    user_id: int
    email: EmailStr
    username: str
    is_active: bool
    email_verified: bool
    last_login_at: datetime | None = None
    created_at: datetime
    updated_at: datetime
    deleted_at: datetime | None = None
    roles: list[str] = Field(default_factory=list)
    player: PlayerBrief | None = None


class RegisterIn(ORMModel):
    email: EmailStr = Field(examples=["newbie@example.com"])
    username: str = Field(min_length=3, max_length=30, examples=["newbie"])
    password: str = Field(min_length=8, max_length=128, examples=["Password123!"])


class RegisterOut(ORMModel):
    message: str
    user: UserOut
    email_verification_token: str | None = Field(
        default=None, description="Возвращается только при EXPOSE_TOKENS=true (dev)"
    )


class LoginIn(ORMModel):
    login: str = Field(min_length=1, max_length=255, description="username или email", examples=["admin"])
    password: str = Field(min_length=1, max_length=128, examples=["Password123!"])


class TokenOut(ORMModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int = Field(description="Время жизни access-токена в секундах")
    user: UserOut


class LogoutOut(ORMModel):
    message: str
    jti: str


class VerifyEmailIn(ORMModel):
    token: str


class ForgotPasswordIn(ORMModel):
    email: EmailStr


class ForgotPasswordOut(ORMModel):
    message: str
    reset_token: str | None = Field(
        default=None, description="Возвращается только при EXPOSE_TOKENS=true (dev)"
    )


class ResetPasswordIn(ORMModel):
    token: str
    new_password: str = Field(min_length=8, max_length=128)


class UserCreate(ORMModel):
    email: EmailStr
    username: str = Field(min_length=3, max_length=30)
    password: str = Field(min_length=8, max_length=128)
    roles: list[str] = Field(default_factory=lambda: ["player"])
    nickname: str | None = Field(default=None, max_length=50)
    is_active: bool = True
    email_verified: bool = True


class UserUpdate(ORMModel):
    email: EmailStr | None = None
    username: str | None = Field(default=None, min_length=3, max_length=30)
    is_active: bool | None = None
    email_verified: bool | None = None
    roles: list[str] | None = Field(
        default=None, description="Если передан — заменяет полный набор ролей"
    )


class BlockIn(ORMModel):
    reason: str | None = Field(default=None, max_length=500)


class AdminResetPasswordIn(ORMModel):
    new_password: str = Field(min_length=8, max_length=128)


class AssignRoleIn(ORMModel):
    role: str = Field(examples=["judge"])


class UserListOut(PageMeta):
    items: list[UserOut]


# --------------------------------------------------------------------------
# Players
# --------------------------------------------------------------------------
class PlayerOut(ORMModel):
    player_id: int
    user_id: int | None = None
    nickname: str
    real_name: str | None = None
    country: str | None = None
    birth_date: date | None = None
    is_banned: bool
    created_at: datetime


class PlayerTeamRef(ORMModel):
    team_id: int
    name: str
    tag: str | None = None
    role: str | None = None
    joined_at: date
    left_at: date | None = None


class PlayerStats(ORMModel):
    matches_played: int = 0
    wins: int = 0
    losses: int = 0


class PlayerDetailOut(PlayerOut):
    current_team: PlayerTeamRef | None = None
    team_history: list[PlayerTeamRef] = Field(default_factory=list)
    stats: PlayerStats = Field(default_factory=PlayerStats)


class PlayerUpdate(ORMModel):
    nickname: str | None = Field(default=None, min_length=1, max_length=50)
    real_name: str | None = Field(default=None, max_length=100)
    country: str | None = Field(default=None, min_length=2, max_length=2)
    birth_date: date | None = None


class BanIn(ORMModel):
    reason: str = Field(default="manual ban", max_length=500)


class PlayerListOut(PageMeta):
    items: list[PlayerOut]


# --------------------------------------------------------------------------
# Teams & applications
# --------------------------------------------------------------------------
class TeamOut(ORMModel):
    team_id: int
    name: str
    tag: str | None = None
    logo_url: str | None = None
    created_by: int | None = None
    created_at: datetime
    disbanded_at: datetime | None = None
    members_count: int | None = None


class TeamCreate(ORMModel):
    name: str = Field(min_length=1, max_length=100)
    tag: str | None = Field(default=None, min_length=1, max_length=10)


class TeamUpdate(ORMModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    tag: str | None = Field(default=None, min_length=1, max_length=10)
    logo_url: str | None = None


class TeamMemberOut(ORMModel):
    player_id: int
    user_id: int | None = None
    nickname: str
    real_name: str | None = None
    country: str | None = None
    is_banned: bool
    role: str | None = None
    joined_at: date
    left_at: date | None = None


class TeamTournamentRef(ORMModel):
    tournament_id: int
    name: str
    status: str
    seed: int | None = None


class TeamDetailOut(TeamOut):
    members: list[TeamMemberOut] = Field(default_factory=list)
    tournaments: list[TeamTournamentRef] = Field(default_factory=list)


class ApplicationIn(ORMModel):
    message: str | None = Field(default=None, max_length=2000)


class ApplicationOut(ORMModel):
    application_id: int
    team_id: int
    team_name: str | None = None
    player_id: int
    nickname: str | None = None
    message: str | None = None
    status: str
    reviewed_by: int | None = None
    reviewed_at: datetime | None = None
    created_at: datetime


class ApplicationListOut(PageMeta):
    items: list[ApplicationOut]


class MemberRoleUpdate(ORMModel):
    role: MemberRole


class TeamListOut(PageMeta):
    items: list[TeamOut]


# --------------------------------------------------------------------------
# Tournaments
# --------------------------------------------------------------------------
class TournamentOut(ORMModel):
    tournament_id: int
    name: str
    description: str | None = None
    format: str
    status: str
    prize_pool: Decimal | None = None
    max_teams: int | None = None
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    created_by: int | None = None
    created_at: datetime
    participants_count: int | None = None


class TournamentCreate(ORMModel):
    name: str = Field(min_length=1, max_length=150)
    format: TournamentFormat
    description: str | None = None
    prize_pool: Decimal | None = Field(default=None, ge=0)
    max_teams: int | None = Field(default=None, ge=2)
    starts_at: datetime | None = None
    ends_at: datetime | None = None


class TournamentUpdate(ORMModel):
    name: str | None = Field(default=None, min_length=1, max_length=150)
    description: str | None = None
    format: TournamentFormat | None = None
    prize_pool: Decimal | None = Field(default=None, ge=0)
    max_teams: int | None = Field(default=None, ge=2)
    starts_at: datetime | None = None
    ends_at: datetime | None = None


class TournamentStatusIn(ORMModel):
    status: TournamentStatus


class ParticipantOut(ORMModel):
    team_id: int
    name: str
    tag: str | None = None
    seed: int | None = None
    registered_at: datetime


class RegisterTeamIn(ORMModel):
    team_id: int
    seed: int | None = Field(default=None, ge=1)


class LeaderboardRow(ORMModel):
    team_id: int
    team_name: str
    tag: str | None = None
    matches_played: int
    wins: int
    losses: int
    score_for: int
    score_against: int
    score_diff: int
    points: int


class TournamentDetailOut(TournamentOut):
    participants: list[ParticipantOut] = Field(default_factory=list)


class TournamentListOut(PageMeta):
    items: list[TournamentOut]


# --------------------------------------------------------------------------
# Matches
# --------------------------------------------------------------------------
class GameOut(ORMModel):
    match_id: int
    game_number: int
    map_name: str | None = None
    score_a: int
    score_b: int
    submitted_by: int | None = None
    approved_by: int | None = None
    approved_at: datetime | None = None
    winner_team_id: int | None = None


class MatchOut(ORMModel):
    match_id: int
    tournament_id: int
    tournament_name: str | None = None
    round_number: int | None = None
    match_number: int | None = None
    team_a_id: int | None = None
    team_b_id: int | None = None
    team_a_name: str | None = None
    team_b_name: str | None = None
    best_of: int
    score_a: int
    score_b: int
    status: str
    scheduled_at: datetime | None = None
    finished_at: datetime | None = None
    next_match_id: int | None = None
    next_slot: str | None = None
    winner_team_id: int | None = None
    winner_team_name: str | None = None


class MatchDetailOut(MatchOut):
    games: list[GameOut] = Field(default_factory=list)


class MatchCreate(ORMModel):
    tournament_id: int
    round_number: int | None = Field(default=None, ge=0)
    match_number: int | None = Field(default=None, ge=1)
    team_a_id: int | None = None
    team_b_id: int | None = None
    best_of: Literal[1, 3, 5] = 1
    scheduled_at: datetime | None = None
    next_match_id: int | None = None
    next_slot: Literal["A", "B"] | None = None


class MatchUpdate(ORMModel):
    round_number: int | None = Field(default=None, ge=0)
    match_number: int | None = Field(default=None, ge=1)
    team_a_id: int | None = None
    team_b_id: int | None = None
    best_of: Literal[1, 3, 5] | None = None
    scheduled_at: datetime | None = None
    next_match_id: int | None = None
    next_slot: Literal["A", "B"] | None = None


class GameSubmitIn(ORMModel):
    game_number: int = Field(ge=1)
    map_name: str | None = Field(default=None, max_length=50)
    score_a: int = Field(ge=0)
    score_b: int = Field(ge=0)


class MatchApproveIn(ORMModel):
    score_a: int | None = Field(default=None, ge=0)
    score_b: int | None = Field(default=None, ge=0)


class MatchRejectIn(ORMModel):
    reason: str | None = Field(default=None, max_length=500)


class CancelIn(ORMModel):
    reason: str = Field(min_length=1, max_length=500)


class BracketRound(ORMModel):
    round_number: int
    matches: list[MatchOut]


class BracketOut(ORMModel):
    tournament_id: int
    format: str
    rounds: list[BracketRound]


class MatchListOut(PageMeta):
    items: list[MatchOut]


# --------------------------------------------------------------------------
# Tickets
# --------------------------------------------------------------------------
class TicketOut(ORMModel):
    ticket_id: int
    author_id: int | None = None
    author_username: str | None = None
    subject: str
    body: str
    category: str
    status: str
    priority: str
    entity_type: str | None = None
    entity_id: int | None = None
    assigned_to: int | None = None
    assigned_username: str | None = None
    resolved_at: datetime | None = None
    created_at: datetime


class TicketCreate(ORMModel):
    subject: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1)
    category: TicketCategory
    priority: TicketPriority = "normal"
    entity_type: EntityType | None = None
    entity_id: int | None = Field(default=None, ge=1)


class TicketUpdate(ORMModel):
    status: TicketStatus | None = None
    priority: TicketPriority | None = None
    assigned_to: int | None = None


class TicketAssignIn(ORMModel):
    judge_id: int | None = Field(default=None, description="По умолчанию — текущий судья")


class TicketResolveIn(ORMModel):
    resolution: str | None = Field(default=None, max_length=1000)
    ban_player: bool = Field(
        default=False, description="Забанить игрока, если тикет привязан к player"
    )


class TicketRejectIn(ORMModel):
    reason: str | None = Field(default=None, max_length=1000)


class TicketListOut(PageMeta):
    items: list[TicketOut]


# --------------------------------------------------------------------------
# Audit / analytics
# --------------------------------------------------------------------------
class AuditRow(ORMModel):
    id: int
    user_id: int | None = None
    username: str | None = None
    action: str
    entity_type: str | None = None
    entity_id: int | None = None
    old_values: Any = None
    new_values: Any = None
    ip_address: str | None = None
    user_agent: str | None = None
    created_at: datetime


class AuditListOut(PageMeta):
    items: list[AuditRow]


class LoginAttemptRow(ORMModel):
    id: int
    user_id: int | None = None
    username: str
    success: bool
    failure_reason: str | None = None
    ip_address: str | None = None
    user_agent: str | None = None
    created_at: datetime


class LoginAttemptListOut(PageMeta):
    items: list[LoginAttemptRow]


class BannedPlayerRow(ORMModel):
    nickname: str
    categories: str | None = None


class TournamentAboveAverageRow(ORMModel):
    tournament_id: int
    name: str
    format: str
    prize_pool: Decimal | None = None
    max_teams: int | None = None


class PendingApplicationsRow(ORMModel):
    team_id: int
    name: str
    pending_apps: int


class MatchOutcomeRow(ORMModel):
    match_id: int
    tournament: str
    round_number: int | None = None
    match_number: int | None = None
    team_a: str | None = None
    team_b: str | None = None
    score: str
    outcome: str


class JudgeWorkloadRow(ORMModel):
    judge: str
    category: str
    cnt: int


class CountryStatsRow(ORMModel):
    country: str
    players_cnt: int
    banned_cnt: int
    avg_age: Decimal | None = None


class TeamScoreRow(ORMModel):
    name: str
    total_score: int


class TicketSLARow(ORMModel):
    ticket_id: int
    subject: str
    status: str
    created_at: datetime
    sla_state: str


class OverviewStats(ORMModel):
    users: int
    players: int
    teams: int
    tournaments: int
    matches: int
    open_tickets: int
    banned_players: int
