import { useState } from 'react'

/**
 * Post meme files to the upload endpoint.
 *
 * This uses XMLHttpRequest, because `fetch` reports no upload progress.
 *
 * @param {FormData} formData - Form that holds the files.
 * @param {(percent: number) => void} onProgress - Receives the uploaded share, from 0 to 100, if the browser knows it.
 * @returns {Promise<object | null>} The response body, or null if it is not JSON.
 * @throws {Error} If the request fails, with the message of the API or a default one.
 */
function postUpload(formData, onProgress) {
  return new Promise((resolve, reject) => {
    const request = new XMLHttpRequest()
    request.open('POST', '/api/memes/upload')
    // With this type, a body that is not JSON, such as the error page of a proxy, reads as null.
    request.responseType = 'json'
    request.upload.onprogress = (event) => {
      if (event.lengthComputable && event.total > 0) {
        onProgress(Math.round((event.loaded / event.total) * 100))
      }
    }
    // This event also ends a request without a response, which has the status 0.
    request.onloadend = () => {
      const data = request.response
      if (request.status >= 200 && request.status < 300) {
        resolve(data)
      } else {
        reject(new Error(data?.error?.message || data?.detail || 'Upload failed.'))
      }
    }
    request.send(formData)
  })
}

/**
 * Manage the upload of meme files, with its progress and its result messages.
 *
 * @param {object} options
 * @param {(created: object[]) => void} options.onCreated - Receives the result items of the stored files, if any.
 * @returns {object} Upload state and the upload action consumed by the app shell.
 */
export default function useUpload({ onCreated }) {
  const [uploadProgress, setUploadProgress] = useState(0)
  const [uploadMessage, setUploadMessage] = useState('')
  const [uploadErrors, setUploadErrors] = useState([])

  /**
   * Upload the selected files in one request. An empty selection does nothing.
   *
   * @param {FileList | File[] | null} fileList - Files from the picker or a drop.
   */
  async function uploadFiles(fileList) {
    const files = Array.from(fileList || [])
    if (!files.length) {
      return
    }

    const formData = new FormData()
    files.forEach((file) => formData.append('files', file))

    try {
      setUploadProgress(0)
      setUploadMessage(`Uploading ${files.length} meme${files.length === 1 ? '' : 's'}...`)
      setUploadErrors([])

      const data = await postUpload(formData, setUploadProgress)

      const items = data?.items || []
      const created = items.filter((item) => item.status === 'created')
      const errors = items
        .filter((item) => item.status === 'error')
        .map((item) => `${item.filename}: ${item.error}`)

      setUploadErrors(errors)
      setUploadProgress(created.length ? 100 : 0)

      if (created.length) {
        setUploadMessage(
          `${created.length} meme${created.length === 1 ? '' : 's'} uploaded. Analysis is running in the background.`
        )
        onCreated(created)
      } else {
        setUploadMessage('No files were uploaded.')
      }
    } catch (error) {
      setUploadMessage(error.message)
      setUploadErrors([error.message])
      setUploadProgress(0)
    }
  }

  return {
    uploadProgress,
    uploadMessage,
    uploadErrors,
    uploadFiles
  }
}
