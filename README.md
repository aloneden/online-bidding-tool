# Online Bidding Tool

A small classroom auction app. The instructor creates auction rounds, puts the generated QR code on a slide, and students submit their name, real value, and bid from their phones. The instructor dashboard shows every bid, the highest bidder, that bidder's value and bid, and a CSV export.

## Deploy as a Public Website

The simplest path is Render, because this app can use SQLite on a persistent disk. Render requires a paid web service for persistent disks; the blueprint uses the Starter plan. Do not deploy this SQLite version on a free ephemeral web service, because bids can disappear when the service restarts or spins down.

1. Push this repository to GitHub.
2. Go to Render and create a new **Blueprint** from the repository.
3. Render will read `render.yaml` and create the web service plus a persistent disk mounted at `/var/data`.
4. Set these environment variables in Render:
   - `TEACHER_PASSWORD`: the password you will use to create rounds and view the round list.
   - `PUBLIC_BASE_URL`: your Render URL, for example `https://classroom-auction-tool.onrender.com`.
5. Deploy.
6. Open the public URL, sign in with your teacher password, create a round, and put the QR code on your slide.

Students only need the QR code or student link. They do not need the teacher password.

## Run Locally

```bash
python3 app.py
```

Open the teacher dashboard shown in the terminal, usually:

```text
http://127.0.0.1:8000
```

For local testing with a teacher password:

```bash
TEACHER_PASSWORD=change-me python3 app.py
```

If you host the app somewhere other than Render, set `PUBLIC_BASE_URL` so generated links and QR codes use the reachable public address:

```bash
PUBLIC_BASE_URL=https://your-host.example python3 app.py
```

## Classroom Flow

1. Create a new round from the teacher dashboard.
2. Put the QR code, or the student link, on your slide.
3. Students enter their name, real value, and bid.
4. Watch the results update live on the teacher dashboard.
5. Close bidding when the round is over.
6. Export the CSV if you want the raw data.

## Notes

- Each round has a separate student code and a separate teacher dashboard link.
- If a student submits again with the same name in the same round, the app updates their previous bid.
- Data is stored in `data/auctions.sqlite3` locally, or in `DATA_DIR/auctions.sqlite3` when `DATA_DIR` is set.
- On a public deployment, set `TEACHER_PASSWORD` so only you can create rounds and see the round list.
- This is designed for classroom use, not for high-stakes production auctions.
