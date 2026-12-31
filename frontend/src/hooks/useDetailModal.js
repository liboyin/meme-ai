import { useEffect, useRef, useState } from 'react'
import readJson from '../readJson'

/**
 * Manage the detail dialog: load, edit, and delete one meme.
 *
 * A save or a delete can end after the user closed the dialog or opened another meme. It then still updates the
 * gallery and the search results, but it leaves the dialog alone. Until it ends, its meme stays locked, also after the
 * user opens it again. Otherwise, a late response could hide or undo a newer change.
 *
 * @param {object} options
 * @param {(id: number) => void} options.removePendingById - Stops tracking the analysis of a changed meme.
 * @param {() => void} options.refreshCollection - Loads the gallery page again.
 * @param {(meme: object) => void} options.updateSearchResult - Shows an edited meme in the search results.
 * @param {(id: number) => void} options.removeSearchResult - Removes a deleted meme from the search results.
 * @returns {object} Dialog state and actions consumed by the app shell.
 */
export default function useDetailModal({
  removePendingById,
  refreshCollection,
  updateSearchResult,
  removeSearchResult
}) {
  const [detailId, setDetailId] = useState(null)
  const [detail, setDetail] = useState(null)
  const [detailLoading, setDetailLoading] = useState(false)
  const [busyIds, setBusyIds] = useState([])
  const [detailLoadError, setDetailLoadError] = useState('')
  const [loadAttempt, setLoadAttempt] = useState(0)
  const [detailError, setDetailError] = useState('')
  const openIdRef = useRef(null)
  const shownSavesRef = useRef(0)
  const detailSaving = busyIds.includes(detailId)

  useEffect(() => {
    let cancelled = false

    async function loadDetail() {
      setDetailLoadError('')
      if (detailId === null) {
        setDetail(null)
        setDetailLoading(false)
        setDetailError('')
        return
      }

      const shownSaves = shownSavesRef.current
      // A save that ended meanwhile gave newer details, so neither the response nor a failure matters.
      const isOutdated = () => cancelled || shownSavesRef.current !== shownSaves
      try {
        setDetailLoading(true)
        setDetailError('')
        const response = await fetch(`/api/memes/${detailId}`)
        const data = await readJson(response)
        if (!isOutdated()) {
          setDetail(data)
        }
      } catch (error) {
        if (!isOutdated()) {
          setDetailLoadError(error.message || 'Could not load meme details.')
        }
      } finally {
        if (!cancelled) {
          setDetailLoading(false)
        }
      }
    }

    loadDetail()

    return () => {
      cancelled = true
    }
  }, [detailId, loadAttempt])

  /**
   * Lock a meme until its save or delete has ended.
   *
   * @param {number} id - The ID of the meme.
   */
  function lock(id) {
    setBusyIds((ids) => [...ids, id])
  }

  /**
   * Unlock a meme after its save or delete.
   *
   * @param {number} id - The ID of the meme.
   */
  function unlock(id) {
    setBusyIds((ids) => ids.filter((busyId) => busyId !== id))
  }

  /**
   * Open the dialog with the known fields of a meme, and load the rest.
   *
   * The keyboard can reach a card behind the dialog. The card of the open meme changes nothing, because its text can
   * be older than the loaded details.
   *
   * @param {object} meme - The meme of the selected card.
   */
  function openDetail(meme) {
    if (meme.id === openIdRef.current) {
      return
    }
    openIdRef.current = meme.id
    setDetailId(meme.id)
    setDetail(meme)
    setDetailError('')
  }

  /** Load the details of the open meme again after a failure. */
  function retryLoad() {
    setLoadAttempt((attempt) => attempt + 1)
  }

  /** Close the dialog and drop its state. */
  function closeDetail() {
    openIdRef.current = null
    setDetailId(null)
    setDetail(null)
    setDetailError('')
  }

  /**
   * Save the edited fields of the open meme.
   *
   * @param {object} fields - The searchable fields, as the API expects them.
   * @returns {Promise<object | null>} The saved meme, or null if no meme is open.
   * @throws {Error} If the save fails, so that the dialog keeps the draft.
   */
  async function saveMemeDetails(fields) {
    if (detailId === null) {
      return null
    }

    try {
      lock(detailId)
      setDetailError('')
      const response = await fetch(`/api/memes/${detailId}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(fields)
      })
      const data = await readJson(response)

      if (openIdRef.current === detailId) {
        shownSavesRef.current += 1
        setDetail(data)
        // The saved details are current, so an earlier failure to load them no longer matters.
        setDetailLoadError('')
      }
      removePendingById(detailId)
      updateSearchResult(data)
      refreshCollection()
      return data
    } catch (error) {
      if (openIdRef.current === detailId) {
        setDetailError(error.message || 'Save failed.')
      }
      throw error
    } finally {
      unlock(detailId)
    }
  }

  /**
   * Delete a meme, and close its dialog if that succeeds. The dialog shows a failure.
   *
   * @param {number} id - The ID of the meme.
   */
  async function deleteMeme(id) {
    try {
      lock(id)
      setDetailError('')
      const response = await fetch(`/api/memes/${id}`, { method: 'DELETE' })
      await readJson(response)
      removePendingById(id)
      removeSearchResult(id)
      if (openIdRef.current === id) {
        closeDetail()
      }
      refreshCollection()
    } catch (error) {
      if (openIdRef.current === id) {
        setDetailError(error.message || 'Delete failed.')
      }
    } finally {
      unlock(id)
    }
  }

  return {
    detailId,
    detail,
    detailLoading,
    detailLoadError,
    detailSaving,
    detailError,
    openDetail,
    retryLoad,
    closeDetail,
    saveMemeDetails,
    deleteMeme
  }
}
