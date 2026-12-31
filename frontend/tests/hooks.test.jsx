import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, renderHook, waitFor } from '@testing-library/react'
import useDetailModal from '../src/hooks/useDetailModal'
import useMemesCollection from '../src/hooks/useMemesCollection'
import usePendingPolling from '../src/hooks/usePendingPolling'
import useSearch from '../src/hooks/useSearch'
import useUpload from '../src/hooks/useUpload'
import installFakeXhr from './fakeXhr'

function makeResponse(data, ok = true) {
  return {
    ok,
    json: vi.fn(async () => data)
  }
}

/** Return a response whose body is not JSON, such as the error page of a proxy. */
function makeHtmlResponse(ok = false) {
  return {
    ok,
    json: vi.fn(async () => {
      throw new SyntaxError("Unexpected token '<'")
    })
  }
}

function deferred() {
  let resolve
  const promise = new Promise((nextResolve) => {
    resolve = nextResolve
  })
  return { promise, resolve }
}

beforeEach(() => {
  vi.useRealTimers()
  global.fetch = vi.fn()
})

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  vi.useRealTimers()
})

describe('useMemesCollection', () => {
  it('resets pagination on sort changes and falls back to the default sort', async () => {
    global.fetch
      .mockResolvedValueOnce(makeResponse({ items: [{ id: 1 }], total: 80 }))
      .mockResolvedValueOnce(makeResponse({ items: [{ id: 2 }], total: 80 }))
      .mockResolvedValueOnce(makeResponse({ items: [{ id: 3 }], total: 80 }))
      .mockResolvedValueOnce(makeResponse({ items: [{ id: 4 }], total: 80 }))

    const { result } = renderHook(() => useMemesCollection())

    await waitFor(() => {
      expect(result.current.memes).toEqual([{ id: 1 }])
    })
    expect(global.fetch).toHaveBeenNthCalledWith(
      1,
      '/api/memes?page=1&page_size=40&sort_by=uploaded_at&sort_order=desc'
    )

    act(() => {
      result.current.setPage(2)
    })
    await waitFor(() => {
      expect(global.fetch).toHaveBeenNthCalledWith(
        2,
        '/api/memes?page=2&page_size=40&sort_by=uploaded_at&sort_order=desc'
      )
    })

    act(() => {
      result.current.setSortOption('filename_asc')
    })
    await waitFor(() => {
      expect(result.current.page).toBe(1)
      expect(global.fetch).toHaveBeenNthCalledWith(
        3,
        '/api/memes?page=1&page_size=40&sort_by=filename&sort_order=asc'
      )
    })

    act(() => {
      result.current.setSortOption('bogus')
    })
    await waitFor(() => {
      expect(global.fetch).toHaveBeenNthCalledWith(
        4,
        '/api/memes?page=1&page_size=40&sort_by=uploaded_at&sort_order=desc'
      )
    })
  })

  it('falls back to empty array and zero total when response has no items or total', async () => {
    global.fetch.mockResolvedValueOnce(makeResponse({}))

    const { result } = renderHook(() => useMemesCollection())

    await waitFor(() => {
      expect(result.current.memes).toEqual([])
    })
    expect(result.current.total).toBe(0)
  })

  it.each([
    ['is rejected by the API', () => makeResponse({}, false)],
    ['throws without a message', () => Promise.reject({})]
  ])('shows a default message when the collection request %s', async (_case, response) => {
    global.fetch.mockImplementationOnce(response)

    const { result } = renderHook(() => useMemesCollection())

    await waitFor(() => {
      expect(result.current.collectionError).toBe('Could not load memes.')
    })
  })

  it('hides the failure of a request that a newer request replaced', async () => {
    let rejectFirst
    global.fetch
      .mockImplementationOnce(
        () =>
          new Promise((_resolve, reject) => {
            rejectFirst = reject
          })
      )
      .mockResolvedValueOnce(makeResponse({ items: [{ id: 2 }], total: 1 }))

    const { result } = renderHook(() => useMemesCollection())

    act(() => {
      result.current.setSortOption('filename_asc')
    })
    await waitFor(() => {
      expect(result.current.memes).toEqual([{ id: 2 }])
    })

    await act(async () => {
      rejectFirst(new Error('stale failure'))
    })

    expect(result.current.collectionError).toBe('')
    expect(result.current.memes).toEqual([{ id: 2 }])
  })

  it('ignores late collection responses after unmount', async () => {
    let resolveFetch
    global.fetch.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          resolveFetch = resolve
        })
    )

    const { unmount } = renderHook(() => useMemesCollection())

    unmount()

    await act(async () => {
      resolveFetch(makeResponse({ items: [{ id: 99 }], total: 1 }))
      await Promise.resolve()
      await Promise.resolve()
    })

    expect(global.fetch).toHaveBeenCalledTimes(1)
  })

  it('refreshCollection has a stable identity across re-renders', async () => {
    global.fetch.mockResolvedValue(makeResponse({ items: [], total: 0 }))

    const { result, rerender } = renderHook(() => useMemesCollection())

    await waitFor(() => {
      expect(result.current.memes).toEqual([])
    })

    const first = result.current.refreshCollection
    rerender()
    expect(result.current.refreshCollection).toBe(first)
  })
})

describe('useSearch', () => {
  /** Type a query and wait until the debounced fuzzy search has ended. */
  async function search(result, query) {
    act(() => {
      result.current.setSearchQuery(query)
    })
    await act(async () => {
      await vi.advanceTimersByTimeAsync(300)
    })
  }

  it('skips AI search without a query and resets to gallery mode when cleared', async () => {
    vi.useFakeTimers()
    global.fetch
      .mockResolvedValueOnce(makeResponse({ items: [{ id: 11 }] }))
      .mockResolvedValueOnce(makeResponse({ items: [{ id: 12 }] }))
      .mockResolvedValueOnce(makeResponse({ items: [{ id: 13 }] }))

    const { result } = renderHook(() => useSearch())

    await act(async () => {
      await result.current.runAiSearch()
    })
    expect(global.fetch).not.toHaveBeenCalled()

    act(() => {
      result.current.setSearchQuery('chaos')
    })
    await act(async () => {
      await vi.advanceTimersByTimeAsync(300)
      await Promise.resolve()
      await Promise.resolve()
    })
    expect(result.current.searchMode).toBe('fuzzy')
    expect(result.current.searchResults).toEqual([{ id: 11 }])

    act(() => {
      result.current.setSearchQuery('')
    })
    await act(async () => {
      await Promise.resolve()
    })
    expect(result.current.hasSearchQuery).toBe(false)
    expect(result.current.searchMode).toBe('gallery')
    expect(result.current.searchResults).toEqual([])

    act(() => {
      result.current.setSearchQuery('chaos')
    })
    await act(async () => {
      await vi.advanceTimersByTimeAsync(300)
      await Promise.resolve()
      await Promise.resolve()
    })
    expect(result.current.searchMode).toBe('fuzzy')
    expect(result.current.searchResults).toEqual([{ id: 12 }])

    await act(async () => {
      await result.current.runAiSearch()
      await Promise.resolve()
    })
    expect(result.current.searchMode).toBe('llm')
    expect(result.current.searchResults).toEqual([{ id: 13 }])
  })

  it('drops stale fuzzy responses after cleanup', async () => {
    vi.useFakeTimers()
    let resolveFetch
    global.fetch.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          resolveFetch = resolve
        })
    )

    const { result, unmount } = renderHook(() => useSearch())

    act(() => {
      result.current.setSearchQuery('stale')
    })
    await act(async () => {
      await vi.advanceTimersByTimeAsync(300)
    })

    unmount()

    await act(async () => {
      resolveFetch(makeResponse({ items: [{ id: 77 }] }))
      await Promise.resolve()
      await Promise.resolve()
    })

    expect(global.fetch).toHaveBeenCalledTimes(1)
  })

  it('stops loading when the query is cleared during a fuzzy search', async () => {
    vi.useFakeTimers()
    global.fetch.mockImplementationOnce(() => new Promise(() => {}))

    const { result } = renderHook(() => useSearch())
    act(() => {
      result.current.setSearchQuery('cat')
    })
    await act(async () => {
      await vi.advanceTimersByTimeAsync(300)
    })
    expect(result.current.searchLoading).toBe(true)

    act(() => {
      result.current.setSearchQuery('  ')
    })
    expect(result.current.searchLoading).toBe(false)
  })

  it.each([
    ['the API detail', () => makeResponse({ detail: 'Query too long.' }, false), 'Query too long.'],
    ['a default for a response without a message', () => makeResponse({}, false), 'Fuzzy search failed.'],
    ['a default for an error page that is not JSON', () => makeHtmlResponse(), 'Fuzzy search failed.'],
    ['a default for a page that is not JSON', () => makeHtmlResponse(true), 'Fuzzy search failed.'],
    ['a default for an error without a message', () => Promise.reject({}), 'Fuzzy search failed.']
  ])('reports a failed fuzzy search with %s', async (_case, response, message) => {
    vi.useFakeTimers()
    global.fetch.mockImplementationOnce(response)
    const { result } = renderHook(() => useSearch())

    await search(result, 'test')

    expect(result.current.searchError).toBe(message)
    expect(result.current.searchResults).toEqual([])
    expect(result.current.searchLoading).toBe(false)
  })

  it.each([
    ['succeeds', () => makeResponse({ items: [{ id: 1 }] })],
    ['fails', () => makeResponse({}, false)]
  ])('sends one request for a query whose fuzzy search %s', async (_case, response) => {
    vi.useFakeTimers()
    global.fetch.mockImplementation(async () => response())
    const { result } = renderHook(() => useSearch())

    await search(result, 'cats & dogs')
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000)
    })

    expect(global.fetch.mock.calls).toEqual([['/api/search?q=cats%20%26%20dogs']])
    expect(result.current.searchMode).toBe('fuzzy')
  })

  it('falls back to empty array when fuzzy search returns no items field', async () => {
    vi.useFakeTimers()
    global.fetch.mockResolvedValueOnce(makeResponse({}))
    const { result } = renderHook(() => useSearch())

    await search(result, 'test')

    expect(result.current.searchMode).toBe('fuzzy')
    expect(result.current.searchResults).toEqual([])
    expect(result.current.searchError).toBe('')
  })

  it.each([
    [
      'the nested API message',
      () => makeResponse({ error: { message: 'No API key.' }, detail: 'Detail.' }, false),
      'No API key.'
    ],
    ['the API detail', () => makeResponse({ detail: 'LLM unavailable' }, false), 'LLM unavailable'],
    ['a default for a response without a message', () => makeResponse({}, false), 'AI search failed.'],
    ['a default for an error page that is not JSON', () => makeHtmlResponse(), 'AI search failed.'],
    ['a default for an error without a message', () => Promise.reject({}), 'AI search failed.']
  ])('reports a failed AI search with %s', async (_case, response, message) => {
    vi.useFakeTimers()
    global.fetch
      .mockResolvedValueOnce(makeResponse({ items: [{ id: 1 }] }))
      .mockImplementationOnce(response)
    const { result } = renderHook(() => useSearch())
    await search(result, 'cats')

    await act(async () => {
      await result.current.runAiSearch()
    })

    expect(result.current.searchError).toBe(message)
    expect(result.current.searchMode).toBe('llm')
    expect(result.current.searchResults).toEqual([])
    expect(result.current.llmLoading).toBe(false)
  })

  it('falls back to empty array when AI search returns no items field', async () => {
    vi.useFakeTimers()
    global.fetch
      .mockResolvedValueOnce(makeResponse({ items: [{ id: 1 }] }))
      .mockResolvedValueOnce(makeResponse({}))
    const { result } = renderHook(() => useSearch())
    await search(result, 'cats')

    await act(async () => {
      await result.current.runAiSearch()
    })

    expect(result.current.searchMode).toBe('llm')
    expect(result.current.searchResults).toEqual([])
    expect(result.current.searchError).toBe('')
  })

  it('typing after AI search clears AI results and refreshes fuzzy results', async () => {
    vi.useFakeTimers()
    global.fetch
      .mockResolvedValueOnce(makeResponse({ items: [{ id: 10 }] }))
      .mockResolvedValueOnce(makeResponse({ items: [{ id: 20 }] }))
      .mockResolvedValueOnce(makeResponse({ items: [{ id: 30 }] }))

    const { result } = renderHook(() => useSearch())

    act(() => { result.current.setSearchQuery('cats') })
    await act(async () => {
      await vi.advanceTimersByTimeAsync(300)
      await Promise.resolve()
      await Promise.resolve()
    })
    expect(result.current.searchMode).toBe('fuzzy')

    await act(async () => {
      await result.current.runAiSearch()
      await Promise.resolve()
    })
    expect(result.current.searchMode).toBe('llm')
    expect(result.current.searchResults).toEqual([{ id: 20 }])

    act(() => { result.current.setSearchQuery('cats memes') })
    expect(result.current.searchResults).toEqual([])

    await act(async () => {
      await vi.advanceTimersByTimeAsync(300)
      await Promise.resolve()
      await Promise.resolve()
    })

    expect(global.fetch).toHaveBeenCalledTimes(3)
    expect(result.current.searchMode).toBe('fuzzy')
    expect(result.current.searchResults).toEqual([{ id: 30 }])
  })

  it.each([
    ['success', makeResponse({ items: [{ id: 99 }] })],
    ['failure', makeResponse({ detail: 'Late failure.' }, false)]
  ])('ignores a late AI %s after the query changes', async (_case, response) => {
    vi.useFakeTimers()
    const aiSearch = deferred()
    global.fetch
      .mockResolvedValueOnce(makeResponse({ items: [{ id: 1 }] }))
      .mockImplementationOnce(() => aiSearch.promise)
      .mockResolvedValueOnce(makeResponse({ items: [{ id: 2 }] }))
    const { result } = renderHook(() => useSearch())
    await search(result, 'cats')
    act(() => {
      result.current.runAiSearch()
    })
    await search(result, 'dogs')

    await act(async () => {
      aiSearch.resolve(response)
    })

    expect(result.current.searchMode).toBe('fuzzy')
    expect(result.current.searchResults).toEqual([{ id: 2 }])
    expect(result.current.searchError).toBe('')
  })

  it('keeps the AI results when a slower fuzzy search of the same query ends', async () => {
    vi.useFakeTimers()
    const fuzzySearch = deferred()
    global.fetch
      .mockImplementationOnce(() => fuzzySearch.promise)
      .mockResolvedValueOnce(makeResponse({ items: [{ id: 20 }] }))
    const { result } = renderHook(() => useSearch())
    await search(result, 'cats')
    expect(result.current.searchLoading).toBe(true)

    await act(async () => {
      await result.current.runAiSearch()
    })
    expect(result.current.searchLoading).toBe(false)

    await act(async () => {
      fuzzySearch.resolve(makeResponse({ items: [{ id: 10 }] }))
    })
    expect(result.current.searchMode).toBe('llm')
    expect(result.current.searchResults).toEqual([{ id: 20 }])
  })

  it('keeps the AI results when both searches of a query end at the same time', async () => {
    vi.useFakeTimers()
    const fuzzySearch = deferred()
    const aiSearch = deferred()
    global.fetch
      .mockImplementationOnce(() => fuzzySearch.promise)
      .mockImplementationOnce(() => aiSearch.promise)
    const { result } = renderHook(() => useSearch())
    await search(result, 'cats')
    act(() => {
      result.current.runAiSearch()
    })

    await act(async () => {
      aiSearch.resolve(makeResponse({ items: [{ id: 20 }] }))
      fuzzySearch.resolve(makeResponse({ items: [{ id: 10 }] }))
    })

    expect(result.current.searchMode).toBe('llm')
    expect(result.current.searchResults).toEqual([{ id: 20 }])
  })

  it('sends no fuzzy request when the AI results arrive before it starts', async () => {
    vi.useFakeTimers()
    global.fetch.mockResolvedValueOnce(makeResponse({ items: [{ id: 20 }] }))
    const { result } = renderHook(() => useSearch())
    act(() => {
      result.current.setSearchQuery('cats')
    })

    await act(async () => {
      await result.current.runAiSearch()
    })
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000)
    })

    expect(global.fetch).toHaveBeenCalledTimes(1)
    expect(result.current.searchResults).toEqual([{ id: 20 }])
  })

  it('clears the error of a fuzzy search that failed while a successful AI search ran', async () => {
    vi.useFakeTimers()
    const fuzzySearch = deferred()
    const aiSearch = deferred()
    global.fetch
      .mockImplementationOnce(() => fuzzySearch.promise)
      .mockImplementationOnce(() => aiSearch.promise)
    const { result } = renderHook(() => useSearch())
    await search(result, 'cats')
    act(() => {
      result.current.runAiSearch()
    })
    await act(async () => {
      fuzzySearch.resolve(makeHtmlResponse())
    })
    expect(result.current.searchError).toBe('Fuzzy search failed.')

    await act(async () => {
      aiSearch.resolve(makeResponse({ items: [{ id: 20 }] }))
    })

    expect(result.current.searchError).toBe('')
    expect(result.current.searchResults).toEqual([{ id: 20 }])
  })

  it('shows an edit and a delete in the results without a new search', async () => {
    vi.useFakeTimers()
    global.fetch.mockResolvedValueOnce(
      makeResponse({
        items: [
          { id: 1, description: 'old', score: 9, reason: 'fits' },
          { id: 2, description: 'other' },
          { id: 3, description: 'unwanted' }
        ]
      })
    )
    const { result } = renderHook(() => useSearch())
    await search(result, 'cats')

    act(() => {
      result.current.updateSearchResult({ id: 1, description: 'new' })
      result.current.removeSearchResult(3)
    })
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000)
    })

    expect(result.current.searchResults).toEqual([
      { id: 1, description: 'new', score: 9, reason: 'fits' },
      { id: 2, description: 'other' }
    ])
    expect(global.fetch).toHaveBeenCalledTimes(1)
  })

  it('applies an edit and a delete to a search response that predates them', async () => {
    vi.useFakeTimers()
    const before = [{ id: 1, description: 'old' }, { id: 2 }]
    const fuzzySearch = deferred()
    const aiSearch = deferred()
    global.fetch
      .mockImplementationOnce(() => fuzzySearch.promise)
      .mockImplementationOnce(() => aiSearch.promise)
    const { result } = renderHook(() => useSearch())
    await search(result, 'cats')
    act(() => {
      result.current.runAiSearch()
    })

    act(() => {
      result.current.updateSearchResult({ id: 1, description: 'new' })
      result.current.removeSearchResult(2)
    })

    await act(async () => {
      fuzzySearch.resolve(makeResponse({ items: before }))
    })
    expect(result.current.searchMode).toBe('fuzzy')
    expect(result.current.searchResults).toEqual([{ id: 1, description: 'new' }])

    await act(async () => {
      aiSearch.resolve(makeResponse({ items: before }))
    })
    expect(result.current.searchMode).toBe('llm')
    expect(result.current.searchResults).toEqual([{ id: 1, description: 'new' }])
  })

  it('trusts the response of a query that was typed after an edit', async () => {
    vi.useFakeTimers()
    global.fetch.mockResolvedValueOnce(makeResponse({ items: [{ id: 1, description: 'newer' }] }))
    const { result } = renderHook(() => useSearch())
    act(() => {
      result.current.updateSearchResult({ id: 1, description: 'edited' })
    })

    await search(result, 'cats')

    expect(result.current.searchResults).toEqual([{ id: 1, description: 'newer' }])
  })
})

describe('usePendingPolling', () => {
  it('keeps completed items without starting polling and supports helper updates', async () => {
    global.fetch.mockResolvedValueOnce(
      makeResponse({ items: [{ id: 91, analysis_status: 'done' }] })
    )

    const { result } = renderHook(() =>
      usePendingPolling({ onPendingChanged: vi.fn() })
    )

    await waitFor(() => {
      expect(result.current.pendingItems).toEqual([{ id: 91, analysis_status: 'done' }])
    })
    expect(result.current.pendingCount).toBe(0)
    expect(result.current.pollingActive).toBe(false)

    act(() => {
      result.current.bootstrapPending([{ id: 92, analysis_status: 'pending' }])
    })
    expect(result.current.pendingCount).toBe(1)
    expect(result.current.pollingActive).toBe(true)

    act(() => {
      result.current.removePendingById(92)
      result.current.setPollingActive(false)
    })
    expect(result.current.pendingItems).toEqual([{ id: 91, analysis_status: 'done' }])
    expect(result.current.pollingActive).toBe(false)
  })

  it.each([
    ['throws', () => Promise.reject(new Error('Network error'))],
    ['is rejected by the API', () => makeResponse({ items: [{ id: 1, analysis_status: 'pending' }] }, false)],
    ['gets an error page that is not JSON', () => makeHtmlResponse()]
  ])('does not start polling when the initial status request %s', async (_case, response) => {
    global.fetch.mockImplementationOnce(response)

    const { result } = renderHook(() =>
      usePendingPolling({ onPendingChanged: vi.fn() })
    )
    await act(async () => {})

    expect(global.fetch).toHaveBeenCalledTimes(1)
    expect(result.current.pendingItems).toEqual([])
    expect(result.current.pollingActive).toBe(false)
  })

  it.each([
    ['lists no items', makeResponse({ items: [] })],
    ['fails', makeHtmlResponse()]
  ])('keeps an upload that ends before the initial status request %s', async (_case, response) => {
    const initialStatus = deferred()
    global.fetch.mockImplementationOnce(() => initialStatus.promise)
    const { result } = renderHook(() =>
      usePendingPolling({ onPendingChanged: vi.fn() })
    )
    act(() => {
      result.current.bootstrapPending([{ id: 1, analysis_status: 'pending' }])
    })

    await act(async () => {
      initialStatus.resolve(response)
    })

    expect(result.current.pendingCount).toBe(1)
    expect(result.current.pollingActive).toBe(true)
  })

  /** Return the status entries of pending memes with these IDs. */
  function pendingEntries(...ids) {
    return ids.map((id) => ({ id, analysis_status: 'pending' }))
  }

  it('adds up rapid uploads, and the next poll finds no change', async () => {
    vi.useFakeTimers()
    const onPendingChanged = vi.fn()
    global.fetch
      .mockResolvedValueOnce(makeResponse({ items: [] }))
      .mockResolvedValueOnce(makeResponse({ items: pendingEntries(5, 4, 3, 2, 1) }))
    const { result } = renderHook(() => usePendingPolling({ onPendingChanged }))
    await act(async () => {})

    act(() => {
      result.current.bootstrapPending(pendingEntries(1, 2, 3))
    })
    act(() => {
      result.current.bootstrapPending(pendingEntries(4, 5))
    })
    expect(result.current.pendingCount).toBe(5)

    await act(async () => {
      await vi.advanceTimersByTimeAsync(3000)
    })
    expect(global.fetch).toHaveBeenCalledTimes(2)
    expect(result.current.pendingCount).toBe(5)
    expect(onPendingChanged).not.toHaveBeenCalled()
  })

  it('counts a new meme once when a poll listed it before its upload ended', async () => {
    global.fetch.mockResolvedValueOnce(makeResponse({ items: pendingEntries(2, 1) }))
    const { result } = renderHook(() =>
      usePendingPolling({ onPendingChanged: vi.fn() })
    )
    await act(async () => {})

    act(() => {
      result.current.bootstrapPending(pendingEntries(2, 3))
    })

    expect(result.current.pendingItems).toEqual(pendingEntries(3, 2, 1))
  })

  it('ignores a poll response from before an upload', async () => {
    vi.useFakeTimers()
    const earlyPoll = deferred()
    global.fetch
      .mockResolvedValueOnce(makeResponse({ items: pendingEntries(1) }))
      .mockImplementationOnce(() => earlyPoll.promise)
      .mockResolvedValueOnce(makeResponse({ items: pendingEntries(2) }))
    const onPendingChanged = vi.fn()
    const { result } = renderHook(() => usePendingPolling({ onPendingChanged }))
    await act(async () => {})
    await act(async () => {
      await vi.advanceTimersByTimeAsync(3000)
    })

    act(() => {
      result.current.bootstrapPending(pendingEntries(2))
    })
    await act(async () => {
      earlyPoll.resolve(makeResponse({ items: [] }))
    })
    expect(result.current.pendingCount).toBe(2)
    expect(result.current.pollingActive).toBe(true)

    // The next poll still notices that the first meme is done.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(3000)
    })
    expect(result.current.pendingItems).toEqual(pendingEntries(2))
    expect(onPendingChanged).toHaveBeenCalledTimes(1)
  })

  it('polls when active, calls onPendingChanged when items change, stops when no pending items', async () => {
    vi.useFakeTimers()
    const onPendingChanged = vi.fn()

    global.fetch
      .mockResolvedValueOnce(makeResponse({ items: [{ id: 1, analysis_status: 'pending' }] }))
      .mockResolvedValueOnce(makeResponse({ items: [{ id: 1, analysis_status: 'done' }] }))

    const { result } = renderHook(() =>
      usePendingPolling({ onPendingChanged })
    )

    await act(async () => {
      await Promise.resolve()
      await Promise.resolve()
      await Promise.resolve()
    })

    expect(result.current.pollingActive).toBe(true)

    await act(async () => {
      await vi.advanceTimersByTimeAsync(3000)
      await Promise.resolve()
      await Promise.resolve()
    })

    expect(onPendingChanged).toHaveBeenCalledTimes(1)
    expect(result.current.pendingItems).toEqual([{ id: 1, analysis_status: 'done' }])
    expect(result.current.pollingActive).toBe(false)
  })

  it('stops polling and clears the queue when a poll lists no items', async () => {
    vi.useFakeTimers()
    const onPendingChanged = vi.fn()

    global.fetch
      .mockResolvedValueOnce(makeResponse({ items: [{ id: 1, analysis_status: 'pending' }] }))
      .mockResolvedValueOnce(makeResponse({}))

    const { result } = renderHook(() => usePendingPolling({ onPendingChanged }))

    await act(async () => {
      await vi.advanceTimersByTimeAsync(0)
    })
    expect(result.current.pollingActive).toBe(true)

    await act(async () => {
      await vi.advanceTimersByTimeAsync(3000)
    })

    expect(result.current.pendingItems).toEqual([])
    expect(result.current.pollingActive).toBe(false)
    expect(onPendingChanged).toHaveBeenCalledTimes(1)
  })

  it.each([
    ['throws', () => Promise.reject(new Error('Poll network failure'))],
    ['is rejected by the API', () => makeResponse({ detail: 'Server error' }, false)],
    ['gets an error page that is not JSON', () => makeHtmlResponse()],
    ['gets a page that is not JSON', () => makeHtmlResponse(true)]
  ])('keeps the pending count and polling when a poll %s', async (_case, response) => {
    vi.useFakeTimers()
    const onPendingChanged = vi.fn()
    global.fetch
      .mockResolvedValueOnce(makeResponse({ items: pendingEntries(1) }))
      .mockImplementationOnce(response)
    const { result } = renderHook(() => usePendingPolling({ onPendingChanged }))
    await act(async () => {})

    await act(async () => {
      await vi.advanceTimersByTimeAsync(3000)
    })

    expect(global.fetch).toHaveBeenCalledTimes(2)
    expect(result.current.pendingCount).toBe(1)
    expect(result.current.pollingActive).toBe(true)
    expect(onPendingChanged).not.toHaveBeenCalled()
  })

  it('stops polling after a failed poll when no known item is pending', async () => {
    vi.useFakeTimers()

    global.fetch
      .mockResolvedValueOnce(makeResponse({}))
      .mockRejectedValueOnce(new Error('Poll network failure'))

    const { result } = renderHook(() =>
      usePendingPolling({ onPendingChanged: vi.fn() })
    )

    act(() => {
      result.current.bootstrapPending([{ id: 1, analysis_status: 'error' }])
    })
    expect(result.current.pollingActive).toBe(true)

    await act(async () => {
      await vi.advanceTimersByTimeAsync(3000)
    })

    expect(result.current.pollingActive).toBe(false)
  })

  it('stable onPendingChanged identity does not restart the polling interval', async () => {
    vi.useFakeTimers()

    global.fetch
      .mockResolvedValueOnce(makeResponse({ items: [{ id: 1, analysis_status: 'pending' }] }))
      .mockResolvedValue(makeResponse({ items: [{ id: 1, analysis_status: 'pending' }] }))

    const setIntervalSpy = vi.spyOn(window, 'setInterval')
    const stableCallback = vi.fn()

    const { result, rerender } = renderHook(
      ({ cb }) => usePendingPolling({ onPendingChanged: cb }),
      { initialProps: { cb: stableCallback } }
    )

    await act(async () => {
      await Promise.resolve()
      await Promise.resolve()
      await Promise.resolve()
    })

    expect(result.current.pollingActive).toBe(true)
    const intervalCountAfterStart = setIntervalSpy.mock.calls.length

    rerender({ cb: stableCallback })

    expect(setIntervalSpy.mock.calls.length).toBe(intervalCountAfterStart)
  })
})

describe('useUpload', () => {
  /** Start an upload of files with these names, and return its hook, its request, and a way to answer it. */
  function startUpload(names, onCreated = vi.fn()) {
    const requests = installFakeXhr()
    const { result } = renderHook(() => useUpload({ onCreated }))
    let upload
    act(() => {
      upload = result.current.uploadFiles(names.map((name) => new File(['x'], name)))
    })
    expect(requests).toHaveLength(1)

    async function respond(status, body) {
      await act(async () => {
        requests[0].respond(status, body)
        await upload
      })
    }
    return { result, request: requests[0], respond, onCreated }
  }

  it('posts every file in one form to the upload endpoint', () => {
    const { result, request } = startUpload(['a.png', 'b.png'])

    expect(request.method).toBe('POST')
    expect(request.url).toBe('/api/memes/upload')
    expect(request.data.getAll('files').map((file) => file.name)).toEqual(['a.png', 'b.png'])
    expect(result.current.uploadMessage).toBe('Uploading 2 memes...')
  })

  it('shows the share of the sent bytes while the upload runs', () => {
    const { result, request } = startUpload(['a.png'])

    act(() => {
      request.upload.onprogress({ lengthComputable: true, loaded: 1, total: 3 })
    })
    expect(result.current.uploadProgress).toBe(33)

    act(() => {
      request.upload.onprogress({ lengthComputable: true, loaded: 2, total: 3 })
    })
    expect(result.current.uploadProgress).toBe(67)
  })

  it.each([
    ['an unknown total', { lengthComputable: false, loaded: 1, total: 4 }],
    ['an empty total', { lengthComputable: true, loaded: 0, total: 0 }]
  ])('keeps the progress after an event with %s', (_case, event) => {
    const { result, request } = startUpload(['a.png'])
    act(() => {
      request.upload.onprogress({ lengthComputable: true, loaded: 1, total: 2 })
    })

    act(() => {
      request.upload.onprogress(event)
    })

    expect(result.current.uploadProgress).toBe(50)
  })

  it.each([
    ['the nested API message', 500, { error: { message: 'Nested error.' }, detail: 'Detail.' }, 'Nested error.'],
    ['the API detail', 409, { detail: 'Already stored.' }, 'Already stored.'],
    ['a default for a body that is not JSON', 502, '<html>Bad Gateway</html>', 'Upload failed.'],
    ['a default for a JSON body without a message', 500, {}, 'Upload failed.'],
    ['a default for a network failure', 0, '', 'Upload failed.']
  ])('reports a failed upload with %s', async (_case, status, body, message) => {
    const { result, request, respond, onCreated } = startUpload(['boom.png'])
    act(() => {
      request.upload.onprogress({ lengthComputable: true, loaded: 1, total: 1 })
    })

    await respond(status, body)

    expect(result.current.uploadMessage).toBe('')
    expect(result.current.uploadErrors).toEqual([message])
    expect(result.current.uploadProgress).toBe(0)
    expect(onCreated).not.toHaveBeenCalled()
  })

  it('treats a redirect status as a failure, even with a list of created files', async () => {
    const { result, respond, onCreated } = startUpload(['a.png'])

    await respond(300, { items: [{ filename: 'a.png', status: 'created', id: 1 }] })

    expect(result.current.uploadErrors).toEqual(['Upload failed.'])
    expect(onCreated).not.toHaveBeenCalled()
  })

  it('sends no request when the file picker is cancelled', async () => {
    const requests = installFakeXhr()
    const { result } = renderHook(() => useUpload({ onCreated: vi.fn() }))

    await act(async () => {
      await result.current.uploadFiles(null)
    })

    expect(requests).toEqual([])
    expect(result.current.uploadMessage).toBe('')
  })

  it.each([
    ['lists no items', {}],
    ['is not JSON', 'OK']
  ])('reports that nothing was uploaded when the response %s', async (_case, body) => {
    const { result, respond, onCreated } = startUpload(['a.png'])

    await respond(200, body)

    expect(result.current.uploadMessage).toBe('No files were uploaded.')
    expect(result.current.uploadProgress).toBe(0)
    expect(onCreated).not.toHaveBeenCalled()
  })

  it('counts only created files and lists each failure of a mixed batch', async () => {
    const created = [
      { filename: 'a.png', status: 'created', id: 1 },
      { filename: 'b.png', status: 'created', id: 2 }
    ]
    const { result, respond, onCreated } = startUpload(['a.png', 'b.png', 'c.gif'])

    await respond(200, {
      items: [...created, { filename: 'c.gif', status: 'error', error: 'Unsupported file type' }]
    })

    expect(result.current.uploadMessage).toBe(
      '2 memes uploaded. Analysis is running in the background.'
    )
    expect(result.current.uploadProgress).toBe(100)
    expect(result.current.uploadErrors).toEqual(['c.gif: Unsupported file type'])
    expect(onCreated).toHaveBeenCalledWith(created)
  })
})

describe('useDetailModal', () => {
  /** Render the hook with a mock for each callback. */
  function renderDetailModal() {
    const callbacks = {
      removePendingById: vi.fn(),
      refreshCollection: vi.fn(),
      updateSearchResult: vi.fn(),
      removeSearchResult: vi.fn()
    }
    const { result } = renderHook(() => useDetailModal(callbacks))
    return { result, callbacks }
  }

  /** Open a meme from its card and wait until its details have loaded. */
  async function open(result, id) {
    await act(async () => {
      result.current.openDetail({ id, description: 'preview' })
    })
  }

  it('openDetail shows the card at once and then the details from the API', async () => {
    const details = deferred()
    global.fetch.mockImplementationOnce(() => details.promise)
    const { result } = renderDetailModal()

    await open(result, 1)
    expect(global.fetch).toHaveBeenCalledWith('/api/memes/1')
    expect(result.current.detailId).toBe(1)
    expect(result.current.detail).toEqual({ id: 1, description: 'preview' })
    expect(result.current.detailLoading).toBe(true)

    await act(async () => {
      details.resolve(makeResponse({ id: 1, description: 'a cat' }))
    })
    expect(result.current.detail).toEqual({ id: 1, description: 'a cat' })
    expect(result.current.detailLoading).toBe(false)
  })

  it.each([
    ['the API detail', () => makeResponse({ detail: 'Not found' }, false), 'Not found'],
    ['a default for a response without a message', () => makeResponse({}, false), 'Could not load meme details.'],
    ['a default for an error page that is not JSON', () => makeHtmlResponse(), 'Could not load meme details.'],
    ['a default for an error without a message', () => Promise.reject({}), 'Could not load meme details.']
  ])('reports details that fail to load with %s', async (_case, response, message) => {
    global.fetch.mockImplementationOnce(response)
    const { result } = renderDetailModal()

    await open(result, 11)

    expect(result.current.detailLoadError).toBe(message)
    expect(result.current.detail).toEqual({ id: 11, description: 'preview' })
    expect(result.current.detailLoading).toBe(false)
  })

  it('retryLoad loads the details of the open meme again', async () => {
    const retry = deferred()
    global.fetch
      .mockResolvedValueOnce(makeHtmlResponse())
      .mockImplementationOnce(() => retry.promise)
    const { result } = renderDetailModal()
    await open(result, 11)

    act(() => {
      result.current.retryLoad()
    })
    expect(global.fetch.mock.calls).toEqual([['/api/memes/11'], ['/api/memes/11']])
    expect(result.current.detailLoading).toBe(true)
    expect(result.current.detailLoadError).toBe('')

    await act(async () => {
      retry.resolve(makeResponse({ id: 11, description: 'loaded' }))
    })
    expect(result.current.detail).toEqual({ id: 11, description: 'loaded' })
    expect(result.current.detailLoadError).toBe('')
  })

  it('a failed load does not carry over to the next meme', async () => {
    global.fetch
      .mockResolvedValueOnce(makeHtmlResponse())
      .mockImplementationOnce(() => new Promise(() => {}))
    const { result } = renderDetailModal()
    await open(result, 11)
    act(() => {
      result.current.closeDetail()
    })
    expect(result.current.detailLoadError).toBe('')

    await open(result, 12)

    expect(result.current.detailLoadError).toBe('')
  })

  it('openDetail keeps the loaded details when the card of the open meme is selected again', async () => {
    global.fetch.mockResolvedValueOnce(makeResponse({ id: 11, description: 'newer text' }))
    const { result } = renderDetailModal()
    await open(result, 11)

    await open(result, 11)

    expect(result.current.detail).toEqual({ id: 11, description: 'newer text' })
    expect(global.fetch).toHaveBeenCalledTimes(1)
  })

  it('loadDetail ignores stale responses when detailId changes before the fetch resolves', async () => {
    const firstFetch = deferred()
    global.fetch
      .mockImplementationOnce(() => firstFetch.promise)
      .mockResolvedValueOnce(makeResponse({ id: 8, description: 'second loaded' }))
    const { result } = renderDetailModal()

    await open(result, 7)
    await open(result, 8)
    expect(result.current.detail?.description).toBe('second loaded')
    expect(result.current.detailId).toBe(8)

    await act(async () => {
      firstFetch.resolve(makeResponse({ id: 7, description: 'stale first' }))
    })
    expect(result.current.detail?.description).toBe('second loaded')
  })

  it('closeDetail resets all state to initial values', async () => {
    global.fetch
      .mockResolvedValueOnce(makeResponse({ detail: 'Not found' }, false))
      .mockImplementationOnce(() => new Promise(() => {}))
    const { result } = renderDetailModal()
    await open(result, 2)
    act(() => {
      result.current.saveMemeDetails({})
    })
    expect(result.current.detailSaving).toBe(true)

    act(() => {
      result.current.closeDetail()
    })

    expect(result.current.detailId).toBeNull()
    expect(result.current.detail).toBeNull()
    expect(result.current.detailSaving).toBe(false)
    expect(result.current.detailError).toBe('')
  })

  it('saveMemeDetails puts to the API and updates the dialog, the gallery, and the search results', async () => {
    const saved = { id: 3, description: 'saved' }
    global.fetch
      .mockResolvedValueOnce(makeResponse({ id: 3, description: 'loaded' }))
      .mockResolvedValueOnce(makeResponse(saved))
    const { result, callbacks } = renderDetailModal()
    await open(result, 3)

    await act(async () => {
      await result.current.saveMemeDetails({ description: 'saved' })
    })

    expect(global.fetch).toHaveBeenLastCalledWith(
      '/api/memes/3',
      expect.objectContaining({ method: 'PUT', body: JSON.stringify({ description: 'saved' }) })
    )
    expect(result.current.detail).toEqual(saved)
    expect(result.current.detailSaving).toBe(false)
    expect(callbacks.removePendingById).toHaveBeenCalledWith(3)
    expect(callbacks.updateSearchResult).toHaveBeenCalledWith(saved)
    expect(callbacks.refreshCollection).toHaveBeenCalledTimes(1)
  })

  it.each([
    ['success', makeResponse({ id: 3, description: 'old' })],
    ['failure', makeResponse({ detail: 'Load failed.' }, false)]
  ])('keeps the saved details when the load of the meme ends after the save with a %s', async (_case, response) => {
    const details = deferred()
    global.fetch
      .mockImplementationOnce(() => details.promise)
      .mockResolvedValueOnce(makeResponse({ id: 3, description: 'saved' }))
    const { result } = renderDetailModal()
    await open(result, 3)
    await act(async () => {
      await result.current.saveMemeDetails({ description: 'saved' })
    })

    await act(async () => {
      details.resolve(response)
    })

    expect(result.current.detail).toEqual({ id: 3, description: 'saved' })
    expect(result.current.detailLoadError).toBe('')
    expect(result.current.detailLoading).toBe(false)
  })

  it.each([
    ['success', makeResponse({ id: 3, description: 'saved' }), '', '', 'saved'],
    ['failure', makeResponse({ detail: 'Save blocked.' }, false), 'Could not load meme details.', 'Save blocked.', 'preview']
  ])('a save that ends after a failed load of its reopened meme with a %s', async (
    _case, response, loadError, message, description
  ) => {
    const save = deferred()
    global.fetch
      .mockResolvedValueOnce(makeResponse({ id: 3, description: 'loaded' }))
      .mockImplementationOnce(() => save.promise)
      .mockResolvedValueOnce(makeHtmlResponse())
    const { result } = renderDetailModal()
    await open(result, 3)
    act(() => {
      result.current.saveMemeDetails({ description: 'saved' }).catch(() => {})
    })
    act(() => {
      result.current.closeDetail()
    })
    await open(result, 3)
    expect(result.current.detailLoadError).toBe('Could not load meme details.')

    await act(async () => {
      save.resolve(response)
    })

    expect(result.current.detailLoadError).toBe(loadError)
    expect(result.current.detailError).toBe(message)
    expect(result.current.detail.description).toBe(description)
  })

  it('saveMemeDetails returns null without fetching when detailId is null', async () => {
    const { result } = renderDetailModal()

    const value = await result.current.saveMemeDetails({ description: 'noop' })

    expect(value).toBeNull()
    expect(global.fetch).not.toHaveBeenCalled()
  })

  it.each([
    ['the API detail', () => makeResponse({ detail: 'Save blocked.' }, false), 'Save blocked.'],
    ['a default for a response without a message', () => makeResponse({}, false), 'Save failed.'],
    ['a default for an error page that is not JSON', () => makeHtmlResponse(), 'Save failed.'],
    ['a default for an error without a message', () => Promise.reject({}), 'Save failed.']
  ])('saveMemeDetails rejects and reports a failure with %s', async (_case, response, message) => {
    global.fetch
      .mockResolvedValueOnce(makeResponse({ id: 4, description: 'loaded' }))
      .mockImplementationOnce(response)
    const { result, callbacks } = renderDetailModal()
    await open(result, 4)

    await act(async () => {
      await expect(result.current.saveMemeDetails({ description: 'updated' })).rejects.toBeDefined()
    })

    expect(result.current.detailError).toBe(message)
    expect(result.current.detail?.description).toBe('loaded')
    expect(result.current.detailSaving).toBe(false)
    expect(callbacks.updateSearchResult).not.toHaveBeenCalled()
    expect(callbacks.refreshCollection).not.toHaveBeenCalled()
  })

  it('deleteMeme calls DELETE, closes the dialog, and updates the gallery and the search results', async () => {
    const deletion = deferred()
    global.fetch
      .mockResolvedValueOnce(makeResponse({ id: 5, description: 'loaded' }))
      .mockImplementationOnce(() => deletion.promise)
    const { result, callbacks } = renderDetailModal()
    await open(result, 5)

    act(() => {
      result.current.deleteMeme(5)
    })
    expect(global.fetch).toHaveBeenLastCalledWith('/api/memes/5', { method: 'DELETE' })
    expect(result.current.detailSaving).toBe(true)

    await act(async () => {
      deletion.resolve(makeResponse({ deleted: true }))
    })
    expect(result.current.detailId).toBeNull()
    expect(result.current.detailSaving).toBe(false)
    expect(callbacks.removePendingById).toHaveBeenCalledWith(5)
    expect(callbacks.removeSearchResult).toHaveBeenCalledWith(5)
    expect(callbacks.refreshCollection).toHaveBeenCalledTimes(1)
  })

  it.each([
    ['the API detail', () => makeResponse({ detail: 'Delete blocked.' }, false), 'Delete blocked.'],
    ['a default for a response without a message', () => makeResponse({}, false), 'Delete failed.'],
    ['a default for an error page that is not JSON', () => makeHtmlResponse(), 'Delete failed.'],
    ['a default for an error without a message', () => Promise.reject({}), 'Delete failed.']
  ])('deleteMeme keeps the meme open and reports a failure with %s', async (_case, response, message) => {
    global.fetch
      .mockResolvedValueOnce(makeResponse({ id: 6, description: 'loaded' }))
      .mockImplementationOnce(response)
    const { result, callbacks } = renderDetailModal()
    await open(result, 6)

    await act(async () => {
      await result.current.deleteMeme(6)
    })

    expect(result.current.detailError).toBe(message)
    expect(result.current.detailId).toBe(6)
    expect(result.current.detailSaving).toBe(false)
    expect(callbacks.removeSearchResult).not.toHaveBeenCalled()
    expect(callbacks.refreshCollection).not.toHaveBeenCalled()
  })

  describe.each([
    ['save', (result) => result.current.saveMemeDetails({}).catch(() => {}), 'updateSearchResult'],
    ['delete', (result) => result.current.deleteMeme(1), 'removeSearchResult']
  ])('a %s that ends late', (_action, start, searchCallback) => {
    /** Open the first meme, start the action, and return a way to answer its request. */
    async function startAction() {
      const request = deferred()
      global.fetch
        .mockResolvedValueOnce(makeResponse({ id: 1, description: 'first' }))
        .mockImplementationOnce(() => request.promise)
      const rendered = renderDetailModal()
      await open(rendered.result, 1)
      act(() => {
        start(rendered.result)
      })
      return { ...rendered, request }
    }

    it.each([
      ['success', makeResponse({ id: 1, description: 'late' }), 1],
      ['failure', makeResponse({ detail: 'Late failure.' }, false), 0]
    ])('leaves another open meme alone after a %s', async (_case, response, updates) => {
      const { result, callbacks, request } = await startAction()
      global.fetch
        .mockResolvedValueOnce(makeResponse({ id: 2, description: 'second' }))
        .mockImplementationOnce(() => new Promise(() => {}))
      act(() => {
        result.current.closeDetail()
      })
      await open(result, 2)
      act(() => {
        result.current.saveMemeDetails({})
      })

      await act(async () => {
        request.resolve(response)
      })

      expect(result.current.detailId).toBe(2)
      expect(result.current.detail).toEqual({ id: 2, description: 'second' })
      expect(result.current.detailError).toBe('')
      expect(result.current.detailSaving).toBe(true)
      expect(callbacks[searchCallback]).toHaveBeenCalledTimes(updates)
      expect(callbacks.refreshCollection).toHaveBeenCalledTimes(updates)
    })

    it('keeps its meme locked when the user opens it again', async () => {
      const { result, request } = await startAction()
      global.fetch.mockResolvedValueOnce(makeResponse({ id: 1, description: 'first' }))
      act(() => {
        result.current.closeDetail()
      })
      expect(result.current.detailSaving).toBe(false)

      await open(result, 1)
      expect(result.current.detailSaving).toBe(true)

      await act(async () => {
        request.resolve(makeResponse({ detail: 'Late failure.' }, false))
      })
      expect(result.current.detailSaving).toBe(false)
      expect(result.current.detailError).toBe('Late failure.')
    })

    it('leaves a closed dialog closed', async () => {
      const { result, request } = await startAction()
      act(() => {
        result.current.closeDetail()
      })

      await act(async () => {
        request.resolve(makeResponse({ id: 1, description: 'late' }))
      })

      expect(result.current.detailId).toBeNull()
      expect(result.current.detail).toBeNull()
    })
  })

  it('openDetail leaves the saving state of the previous meme behind', async () => {
    global.fetch
      .mockResolvedValueOnce(makeResponse({ id: 1 }))
      .mockImplementationOnce(() => new Promise(() => {}))
      .mockResolvedValueOnce(makeResponse({ id: 2 }))
    const { result } = renderDetailModal()
    await open(result, 1)
    act(() => {
      result.current.saveMemeDetails({})
    })

    await open(result, 2)

    expect(result.current.detailSaving).toBe(false)
  })
})
