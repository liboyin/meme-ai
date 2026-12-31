import { useEffect, useMemo, useRef, useState } from 'react'
import readJson from '../readJson'

/**
 * Manage fuzzy and AI-backed search state for the meme gallery.
 *
 * @returns {object} Search state and actions consumed by the app shell.
 */
export default function useSearch() {
  const [searchQuery, setRawSearchQuery] = useState('')
  const [searchResults, setSearchResults] = useState([])
  const [searchMode, setSearchMode] = useState('gallery')
  const [searchLoading, setSearchLoading] = useState(false)
  const [llmLoading, setLlmLoading] = useState(false)
  const [searchError, setSearchError] = useState('')
  const latestQueryRef = useRef('')
  const aiRequestIdRef = useRef(0)
  // The edits (a meme) and deletes (null) by ID since the query was typed. A search response can predate them.
  const changedMemesRef = useRef(new Map())

  const hasSearchQuery = useMemo(() => searchQuery.trim().length > 0, [searchQuery])
  const showsAiResults = searchMode === 'llm'

  /**
   * Update the query and reset stale AI results before fuzzy search refreshes.
   *
   * @param {string} nextQuery - New search query from the input.
   */
  function setSearchQuery(nextQuery) {
    const normalizedQuery = String(nextQuery)
    latestQueryRef.current = normalizedQuery
    aiRequestIdRef.current += 1
    changedMemesRef.current.clear()
    setRawSearchQuery(normalizedQuery)
    setSearchMode('gallery')
    setSearchResults([])
    setSearchError('')
    setLlmLoading(false)
    // A cancelled fuzzy search leaves the loading state to the next one, but an empty query starts none.
    if (!normalizedQuery.trim()) {
      setSearchLoading(false)
    }
  }

  /**
   * Apply the known edits and deletes to search results.
   *
   * @param {object[]} results - Search results, which can predate the changes.
   * @returns {object[]} The current results. An edited result keeps its search fields, such as the score.
   */
  function applyChanges(results) {
    const changes = changedMemesRef.current
    return results
      .filter((meme) => changes.get(meme.id) !== null)
      .map((meme) => ({ ...meme, ...changes.get(meme.id) }))
  }

  /**
   * Show an edited meme in the results without a new search, even if it no longer matches the query.
   *
   * @param {object} meme - The saved meme.
   */
  function updateSearchResult(meme) {
    changedMemesRef.current.set(meme.id, meme)
    setSearchResults(applyChanges)
  }

  /**
   * Remove a deleted meme from the results without a new search.
   *
   * @param {number} id - The ID of the deleted meme.
   */
  function removeSearchResult(id) {
    changedMemesRef.current.set(id, null)
    setSearchResults(applyChanges)
  }

  // This depends on showsAiResults and not on searchMode, because the end of a fuzzy search must not start another.
  useEffect(() => {
    if (!hasSearchQuery || showsAiResults) {
      return undefined
    }

    let cancelled = false
    const timeoutId = window.setTimeout(async () => {
      try {
        setSearchLoading(true)
        setSearchError('')
        const response = await fetch(`/api/search?q=${encodeURIComponent(searchQuery)}`)
        const data = await readJson(response)
        if (cancelled) {
          return
        }
        setSearchMode('fuzzy')
        setSearchResults(applyChanges(data.items || []))
      } catch (error) {
        if (!cancelled) {
          setSearchMode('fuzzy')
          setSearchResults([])
          setSearchError(error.message || 'Fuzzy search failed.')
        }
      } finally {
        if (!cancelled) {
          setSearchLoading(false)
        }
      }
    }, 300)

    return () => {
      cancelled = true
      window.clearTimeout(timeoutId)
    }
  }, [hasSearchQuery, searchQuery, showsAiResults])

  async function runAiSearch() {
    if (!hasSearchQuery) {
      return
    }

    const requestQuery = searchQuery.trim()
    const requestId = aiRequestIdRef.current + 1
    aiRequestIdRef.current = requestId

    try {
      setLlmLoading(true)
      setSearchError('')
      const response = await fetch('/api/search/llm', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ query: requestQuery, top_n: 20 })
      })
      const data = await readJson(response)
      if (aiRequestIdRef.current !== requestId || latestQueryRef.current.trim() !== requestQuery) {
        return
      }
      setSearchMode('llm')
      setSearchResults(applyChanges(data.items || []))
    } catch (error) {
      if (aiRequestIdRef.current !== requestId || latestQueryRef.current.trim() !== requestQuery) {
        return
      }
      setSearchMode('llm')
      setSearchResults([])
      setSearchError(error.message || 'AI search failed.')
    } finally {
      if (aiRequestIdRef.current === requestId) {
        setLlmLoading(false)
        // The AI results cancel a fuzzy search that still runs, so it cannot reset its own loading state.
        setSearchLoading(false)
      }
    }
  }

  return {
    hasSearchQuery,
    searchQuery,
    setSearchQuery,
    searchResults,
    searchMode,
    searchLoading,
    llmLoading,
    searchError,
    runAiSearch,
    updateSearchResult,
    removeSearchResult
  }
}
