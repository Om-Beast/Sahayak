-- Demo HR database for Kestrel Systems (fictional company, fake people).
-- Idempotent: safe to run on every start.

CREATE TABLE IF NOT EXISTS employees (
    id           TEXT PRIMARY KEY,               -- e.g. E1001
    full_name    TEXT NOT NULL,
    work_email   TEXT NOT NULL UNIQUE,
    phone        TEXT NOT NULL,
    pan          TEXT NOT NULL,                  -- sensitive: never returned by any tool
    monthly_ctc  INTEGER NOT NULL,               -- sensitive: never returned by any tool
    department   TEXT NOT NULL,
    title        TEXT NOT NULL,
    manager_id   TEXT REFERENCES employees(id),
    location     TEXT NOT NULL,
    join_date    DATE NOT NULL
);

CREATE TABLE IF NOT EXISTS leave_balances (
    employee_id  TEXT NOT NULL REFERENCES employees(id),
    leave_type   TEXT NOT NULL CHECK (leave_type IN ('casual', 'sick', 'earned', 'comp_off')),
    year         INTEGER NOT NULL,
    entitled     NUMERIC(4,1) NOT NULL,
    used         NUMERIC(4,1) NOT NULL DEFAULT 0,
    PRIMARY KEY (employee_id, leave_type, year)
);

CREATE TABLE IF NOT EXISTS assets (
    asset_tag    TEXT PRIMARY KEY,
    employee_id  TEXT NOT NULL REFERENCES employees(id),
    kind         TEXT NOT NULL,
    model        TEXT NOT NULL,
    issued_on    DATE NOT NULL
);

CREATE TABLE IF NOT EXISTS tickets (
    id           SERIAL PRIMARY KEY,
    employee_id  TEXT NOT NULL REFERENCES employees(id),
    category     TEXT NOT NULL CHECK (category IN ('IT', 'HR', 'Facilities')),
    summary      TEXT NOT NULL,
    priority     TEXT NOT NULL CHECK (priority IN ('low', 'medium', 'high')),
    status       TEXT NOT NULL DEFAULT 'open',
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

INSERT INTO employees (id, full_name, work_email, phone, pan, monthly_ctc, department, title, manager_id, location, join_date) VALUES
  ('E1005', 'Meera Iyer',    'meera.iyer@kestrel.example',    '+91 98450 11005', 'ABCPI1005K', 310000, 'People',      'Head of HR',            NULL,    'Bengaluru', '2019-06-03'),
  ('E1001', 'Ananya Rao',    'ananya.rao@kestrel.example',    '+91 98450 11001', 'ABCPR1001K', 185000, 'Engineering', 'Senior Backend Engineer','E1005', 'Bengaluru', '2022-02-14'),
  ('E1002', 'Rahul Mehta',   'rahul.mehta@kestrel.example',   '+91 98450 11002', 'ABCPM1002K', 160000, 'Sales',       'Account Executive',     'E1005', 'Delhi',     '2023-08-01'),
  ('E1003', 'Priya Nair',    'priya.nair@kestrel.example',    '+91 98450 11003', 'ABCPN1003K', 140000, 'Design',      'Product Designer',      'E1005', 'Bengaluru', '2024-01-08'),
  ('E1004', 'Arjun Singh',   'arjun.singh@kestrel.example',   '+91 98450 11004', 'ABCPS1004K',  90000, 'Engineering', 'AI Engineer Intern',    'E1001', 'Bengaluru', '2026-12-01')
ON CONFLICT (id) DO NOTHING;

INSERT INTO leave_balances (employee_id, leave_type, year, entitled, used) VALUES
  ('E1001', 'casual', 2026, 8, 5),   ('E1001', 'sick', 2026, 10, 2),  ('E1001', 'earned', 2026, 18, 6.5), ('E1001', 'comp_off', 2026, 2, 0),
  ('E1002', 'casual', 2026, 8, 8),   ('E1002', 'sick', 2026, 10, 4),  ('E1002', 'earned', 2026, 18, 12),  ('E1002', 'comp_off', 2026, 0, 0),
  ('E1003', 'casual', 2026, 8, 3),   ('E1003', 'sick', 2026, 10, 1),  ('E1003', 'earned', 2026, 18, 9),   ('E1003', 'comp_off', 2026, 1, 1),
  ('E1004', 'casual', 2026, 0.5, 0), ('E1004', 'sick', 2026, 0.5, 0), ('E1004', 'earned', 2026, 0, 0),   ('E1004', 'comp_off', 2026, 0, 0),
  ('E1005', 'casual', 2026, 8, 2),   ('E1005', 'sick', 2026, 10, 0),  ('E1005', 'earned', 2026, 18, 15),  ('E1005', 'comp_off', 2026, 0, 0)
ON CONFLICT DO NOTHING;

INSERT INTO assets (asset_tag, employee_id, kind, model, issued_on) VALUES
  ('KST-LT-0412', 'E1001', 'laptop',  'MacBook Pro 14 (M3)', '2022-02-14'),
  ('KST-MN-0198', 'E1001', 'monitor', 'Dell U2723QE',        '2023-05-02'),
  ('KST-LT-0533', 'E1002', 'laptop',  'ThinkPad T14 Gen 4',  '2023-08-01'),
  ('KST-LT-0611', 'E1003', 'laptop',  'MacBook Pro 14 (M3)', '2024-01-08'),
  ('KST-LT-0790', 'E1004', 'laptop',  'ThinkPad T14 Gen 5',  '2026-12-01'),
  ('KST-LT-0101', 'E1005', 'laptop',  'MacBook Air 13 (M2)', '2023-01-10')
ON CONFLICT DO NOTHING;
