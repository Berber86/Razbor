// Thin API client. Все запросы — относительные (same-origin):
// в dev их проксирует Vite, в prod API отдаёт собранный фронт сам.

async function request(path, options = {}) {
  const res = await fetch(path, {
    headers: { 'Content-Type': 'application/json' },
    ...options,
  });
  if (!res.ok) {
    let detail = `HTTP ${res.status}`;
    try {
      const body = await res.json();
      detail = body.detail || body.message || detail;
    } catch {
      /* non-JSON error body — оставляем HTTP-статус */
    }
    throw new Error(detail);
  }
  return res.json();
}

export function startSession(query) {
  return request('/api/session/start', {
    method: 'POST',
    body: JSON.stringify({ query }),
  });
}

export function calibrateSession(sessionId, { selected_chips = {}, optional_answers = {}, skipped = false }) {
  return request(`/api/session/${sessionId}/calibrate`, {
    method: 'POST',
    body: JSON.stringify({ selected_chips, optional_answers, skipped }),
  });
}

export function getSession(sessionId) {
  return request(`/api/session/${sessionId}`);
}

export function getHealth() {
  return request('/api/health');
}
