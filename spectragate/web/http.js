export async function request(path, body, raw = false) {
  const options = body === undefined ? {} : {
    method: 'POST', headers: {'Content-Type': 'application/json'}, body: raw ? body : JSON.stringify(body),
  };
  const response = await fetch(`/api/${path}`, options);
  const data = await response.json();
  if (!response.ok) {
    const error = new Error(data.error || '请求失败');
    error.qualification = data.qualification;
    throw error;
  }
  return data;
}
