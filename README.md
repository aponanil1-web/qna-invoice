# Invoice Portal — QNA Publication + Hulkenstein

Multi-portal invoicing with admin/user login. Portal chooser at login,
data fully separated per portal, unslop UI, A4 print memo, book report.

Stores (env switch):
- `DATABASE_URL` set → Postgres (TrueNAS). See TRUENAS_INSTALL.md.
- else → private GitHub repo JSON (`GITHUB_TOKEN`, `DATA_REPO`), Render.
  Passwords are pbkdf2-hashed; plaintext is never stored.

Env: `ADMIN_USER`, `ADMIN_PASSWORD` (first-admin bootstrap), `SESSION_SECRET`,
`PORT`. Design system: unslop by @heydamir.
