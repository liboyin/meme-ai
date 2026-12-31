/**
 * Read the JSON body of an API response.
 *
 * A body that is not JSON, such as the error page of a proxy, never came from the API, so it counts as a failure.
 *
 * @param {Response} response - The response of a request to the API.
 * @returns {Promise<object>} The parsed body of a successful response.
 * @throws {Error} If the status or the body reports a failure, with the message of the API, or with an empty one.
 */
export default async function readJson(response) {
  const data = await response.json().catch(() => null)
  if (!response.ok || data === null) {
    throw new Error(data?.error?.message || data?.detail)
  }
  return data
}
