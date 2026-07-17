# LeRobot Viewer frontend

The browser client for the local, read-only LeRobot dataset viewer. It expects the
FastAPI server on the same origin under `/api/v1`; Vite proxies that path to port
8000 while developing.

```bash
npm install
npm run dev
npm test
npm run build
```

Node 20 or newer is required for development. The production build is emitted to
`../src/lerobot_viewer/static/` for inclusion in the Python wheel, so Node is not
needed at runtime.

Run `npm run generate:api` while the backend is running to materialize its OpenAPI
types. The hand-written boundary models in `src/types.ts` intentionally normalize
both array and envelope responses so frontend/backend development can proceed
independently.
