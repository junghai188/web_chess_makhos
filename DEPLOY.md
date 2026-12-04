# Deploy to Render

1. Push this project to a GitHub repository.
2. In Render, choose **New → Blueprint**, connect the repository, and deploy using `render.yaml`.
3. After deployment, open the service's `onrender.com` URL and share it with players.

The Blueprint uses a persistent disk for the shared leaderboard and one Uvicorn worker so WebSocket rooms are shared by both players. The service and persistent disk use Render's paid Starter plan. Room state is held in memory, so rooms end when the service restarts; rankings remain on the disk.
