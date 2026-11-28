// Baseline load test (SPEC 13, T-P10-02; DEPLOYMENT.md 15): per company up to 1,000
// appointments a day and 100 concurrent sessions, multiplied by the planned number of
// companies (the length of LOAD_TARGETS). Thresholds are SPEC 13's targets:
//   reads (services, availability)  p95 < 300 ms
//   booking commit                  p95 < 1 s
//   chat reply (incl. the model)    p95 < 3 s
// Assumptions (SPEC 15 decisions): reads 2/s per company; 20% of a day's bookings in the
// peak hour; each session sends a message every ~10 s.
//
//   docker run --rm -e LOAD_TARGETS='[...]' -e API_URL=https://api.<domain> \
//     -v "$PWD/deploy/load:/load:ro" grafana/k6:1.8.3 run /load/baseline.js
//
// LOAD_TARGETS: [{"booking_key", "conversation_key", "service_id", "resource_id"}, ...]
// (synthetic companies, never real ones). Output: k6 summary; exit code 99 when a
// threshold fails.
import http from "k6/http";
import { check, sleep } from "k6";

const API = __ENV.API_URL;
const TARGETS = JSON.parse(__ENV.LOAD_TARGETS);
const COMPANIES = TARGETS.length;
const DURATION = __ENV.LOAD_DURATION || "5m";
const SESSIONS = Number(__ENV.LOAD_SESSIONS_PER_COMPANY || 100);
const BOOKINGS_PER_HOUR = Math.ceil(1000 * 0.2) * COMPANIES;

export const options = {
  scenarios: {
    reads: {
      executor: "constant-arrival-rate",
      exec: "reads",
      rate: 2 * COMPANIES,
      timeUnit: "1s",
      duration: DURATION,
      preAllocatedVUs: 10 * COMPANIES,
    },
    bookings: {
      executor: "constant-arrival-rate",
      exec: "booking",
      rate: Math.max(1, Math.round(BOOKINGS_PER_HOUR / 60)),
      timeUnit: "1m",
      duration: DURATION,
      preAllocatedVUs: 5 * COMPANIES,
    },
    sessions: {
      executor: "constant-vus",
      exec: "session",
      vus: SESSIONS * COMPANIES,
      duration: DURATION,
    },
  },
  thresholds: {
    "http_req_duration{kind:read}": ["p(95)<300"],
    "http_req_duration{kind:commit}": ["p(95)<1000"],
    "http_req_duration{kind:chat}": ["p(95)<3000"],
    "http_req_failed": ["rate<0.01"],
    checks: ["rate>0.99"],
  },
  summaryTrendStats: ["avg", "p(50)", "p(95)", "p(99)", "max"],
};

function target() {
  return TARGETS[Math.floor(Math.random() * COMPANIES)];
}

function headers(key, extra = {}) {
  return { Authorization: `Bearer ${key}`, "Content-Type": "application/json", ...extra };
}

function window() {
  const from = new Date(Date.now() + 3 * 86400000);
  const to = new Date(from.getTime() + 20 * 86400000);
  return { from: from.toISOString(), to: to.toISOString() };
}

export function reads() {
  const t = target();
  const { from, to } = window();
  const services = http.get(`${API}/v1/services?limit=50`, {
    headers: headers(t.booking_key),
    tags: { kind: "read", name: "services" },
  });
  check(services, { "services 200": (r) => r.status === 200 });
  const availability = http.get(
    `${API}/v1/availability?service_id=${t.service_id}&resource_id=${t.resource_id}` +
      `&from=${encodeURIComponent(from)}&to=${encodeURIComponent(to)}&limit=50`,
    { headers: headers(t.booking_key), tags: { kind: "read", name: "availability" } },
  );
  check(availability, { "availability 200": (r) => r.status === 200 });
}

export function booking() {
  const t = target();
  const { from, to } = window();
  const availability = http.get(
    `${API}/v1/availability?service_id=${t.service_id}&resource_id=${t.resource_id}` +
      `&from=${encodeURIComponent(from)}&to=${encodeURIComponent(to)}&limit=200`,
    { headers: headers(t.booking_key), tags: { kind: "read", name: "availability" } },
  );
  if (!check(availability, { "availability 200": (r) => r.status === 200 })) return;
  const slots = availability.json("slots");
  if (!slots.length) return;
  const slot = slots[Math.floor(Math.random() * slots.length)];
  const hold = http.post(
    `${API}/v1/holds`,
    JSON.stringify({
      service_id: t.service_id,
      resource_id: t.resource_id,
      start: slot.start,
      client: { email: `load-${__VU}-${__ITER}@example.invalid` },
    }),
    {
      headers: headers(t.booking_key),
      tags: { kind: "write", name: "hold" },
      responseCallback: http.expectedStatuses(201, 409), // a concurrent booking took it
    },
  );
  if (hold.status !== 201) return;
  const commit = http.post(
    `${API}/v1/appointments`,
    JSON.stringify({ hold_id: hold.json("id"), booking_data: {} }),
    { headers: headers(t.booking_key), tags: { kind: "commit", name: "commit" } },
  );
  if (!check(commit, { "commit 201": (r) => r.status === 201 })) return;
  const cancel = http.post(`${API}/v1/appointments/${commit.json("id")}/cancel`, null, {
    headers: headers(t.booking_key),
    tags: { kind: "write", name: "cancel" },
  });
  check(cancel, { "cancel 200": (r) => r.status === 200 });
}

export function session() {
  const t = target();
  const start = http.post(
    `${API}/v1/sessions`,
    JSON.stringify({
      channel: "chat",
      client: { email: `session-${__VU}-${__ITER}@example.invalid` },
      first_message: "Buna ziua, as vrea o programare saptamana viitoare",
    }),
    { headers: headers(t.conversation_key), tags: { kind: "chat", name: "session_start" } },
  );
  if (!check(start, { "session 201": (r) => r.status === 201 })) {
    sleep(10);
    return;
  }
  const id = start.json("session.id");
  for (const text of ["Marti dimineata", "Da, confirm"]) {
    sleep(8 + Math.random() * 4);
    const turn = http.post(`${API}/v1/sessions/${id}/messages`, JSON.stringify({ text }), {
      headers: headers(t.conversation_key),
      tags: { kind: "chat", name: "message" },
      responseCallback: http.expectedStatuses(200, 409), // closed or expired session
    });
    check(turn, { "turn answered": (r) => r.status === 200 || r.status === 409 });
  }
  http.post(`${API}/v1/sessions/${id}/close`, null, {
    headers: headers(t.conversation_key),
    tags: { kind: "chat_close", name: "close" },
    responseCallback: http.expectedStatuses(200, 204, 409),
  });
}
