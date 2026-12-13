"""Read-only analytical queries taken from db/queries/05.sql and db/queries/06.sql.

Kept as plain SQL strings on purpose: the API executes exactly the SQL that was
developed and reviewed in the database part of the project.
"""

BANNED_PLAYERS = """
SELECT
    p.nickname,
    STRING_AGG(DISTINCT tk.category, ', ') AS categories
FROM players p
LEFT JOIN tickets tk ON tk.entity_id = p.player_id AND tk.entity_type = 'player'
WHERE p.is_banned = true
GROUP BY p.player_id, p.nickname
ORDER BY p.nickname
"""

TOURNAMENTS_ABOVE_AVERAGE = """
SELECT tournament_id, name, format, prize_pool, max_teams
FROM tournaments
WHERE prize_pool > (SELECT AVG(prize_pool) FROM tournaments WHERE prize_pool IS NOT NULL)
  AND max_teams <= 8
  AND ends_at IS NOT NULL
ORDER BY prize_pool DESC
"""

PENDING_APPLICATIONS = """
SELECT
    t.team_id,
    t.name,
    (SELECT COUNT(*) FROM applications a
     WHERE a.team_id = t.team_id AND a.status = 'pending') AS pending_apps
FROM teams t
WHERE t.disbanded_at IS NULL
ORDER BY pending_apps DESC, t.name
"""

MATCH_OUTCOMES = """
SELECT
    m.match_id,
    t.name AS tournament,
    m.round_number,
    m.match_number,
    ta.tag AS team_a,
    tb.tag AS team_b,
    m.score_a || ':' || m.score_b AS score,
    CASE
        WHEN m.status <> 'finished' THEN 'не завершён'
        WHEN m.score_a > m.score_b THEN ta.tag || ' победила'
        WHEN m.score_b > m.score_a THEN tb.tag || ' победила'
        ELSE 'ничья'
    END AS outcome
FROM matches m
JOIN tournaments t ON t.tournament_id = m.tournament_id
JOIN teams ta      ON ta.team_id      = m.team_a_id
JOIN teams tb      ON tb.team_id      = m.team_b_id
WHERE m.best_of >= 3
ORDER BY m.tournament_id, m.round_number DESC, m.match_number
"""

JUDGE_WORKLOAD = """
SELECT u.username AS judge, c.category, COUNT(tk.ticket_id) AS cnt
FROM users u
JOIN user_roles ur ON ur.user_id = u.user_id
JOIN roles r       ON r.role_id  = ur.role_id AND r.code = 'judge'
CROSS JOIN (VALUES ('cheating'), ('conduct'), ('bug'), ('other')) AS c(category)
LEFT JOIN tickets tk ON tk.assigned_to = u.user_id AND tk.category = c.category
GROUP BY u.username, c.category
ORDER BY u.username, c.category
"""

COUNTRY_STATS = """
SELECT
    country,
    COUNT(*) AS players_cnt,
    COUNT(*) FILTER (WHERE is_banned) AS banned_cnt,
    ROUND(AVG(date_part('year', age(birth_date)))) AS avg_age
FROM players
WHERE country IS NOT NULL
GROUP BY country
ORDER BY players_cnt DESC, country
"""

TEAM_SCORES = """
SELECT t.name, SUM(CASE WHEN m.team_a_id = t.team_id THEN m.score_a ELSE m.score_b END) AS total_score
FROM teams t
JOIN matches m ON (m.team_a_id = t.team_id OR m.team_b_id = t.team_id)
WHERE m.status = 'finished'
GROUP BY t.name
HAVING SUM(CASE WHEN m.team_a_id = t.team_id THEN m.score_a ELSE m.score_b END) > 10
ORDER BY total_score DESC
"""

TICKETS_SLA = """
SELECT
    ticket_id,
    subject,
    status,
    created_at,
    CASE
        WHEN status = 'open'        AND now() - created_at > interval '7 days'  THEN 'просрочен (open)'
        WHEN status = 'in_progress' AND now() - created_at > interval '3 days'  THEN 'просрочен (in_progress)'
        WHEN status IN ('resolved','rejected')                                   THEN 'закрыт'
        ELSE 'в норме'
    END AS sla_state
FROM tickets
ORDER BY created_at
"""

OVERVIEW = """
SELECT
    (SELECT COUNT(*) FROM users WHERE deleted_at IS NULL) AS users,
    (SELECT COUNT(*) FROM players) AS players,
    (SELECT COUNT(*) FROM teams WHERE disbanded_at IS NULL) AS teams,
    (SELECT COUNT(*) FROM tournaments) AS tournaments,
    (SELECT COUNT(*) FROM matches) AS matches,
    (SELECT COUNT(*) FROM tickets WHERE status IN ('open', 'in_progress')) AS open_tickets,
    (SELECT COUNT(*) FROM players WHERE is_banned) AS banned_players
"""
