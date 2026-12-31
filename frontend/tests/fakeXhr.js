import { vi } from 'vitest'

/**
 * Replace XMLHttpRequest, so that a test controls each request and none reaches a network.
 *
 * The test ends a request with `respond`. The status 0 stands for a network failure, as in a browser.
 * The caller restores the original with `vi.unstubAllGlobals`.
 *
 * @returns {object[]} The sent requests, in order.
 */
export default function installFakeXhr() {
  const requests = []

  vi.stubGlobal('XMLHttpRequest', class {
    responseType = ''
    status = 0
    text = ''
    upload = {}

    open(method, url) {
      this.method = method
      this.url = url
    }

    send(data) {
      this.data = data
      requests.push(this)
    }

    /** Read the body as a browser does: a JSON request whose body is not JSON gives null. */
    get response() {
      if (this.responseType !== 'json') {
        return this.text
      }
      try {
        return JSON.parse(this.text)
      } catch {
        return null
      }
    }

    respond(status, body = '') {
      this.status = status
      this.text = typeof body === 'string' ? body : JSON.stringify(body)
      this.onloadend()
    }
  })

  return requests
}
