import { createElement } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import Sidebar from '../src/components/Sidebar'
import MemeGrid from '../src/components/MemeGrid'
import MemeDetailModal from '../src/components/MemeDetailModal'

afterEach(() => {
  cleanup()
})

describe('Sidebar', () => {
  it('renders search/upload/stats and forwards interactions', () => {
    const onSearchQueryChange = vi.fn()
    const onRunAiSearch = vi.fn()
    const onDrop = vi.fn((event) => event.preventDefault())
    const onChooseFiles = vi.fn()

    render(
      createElement(Sidebar, {
        searchQuery: 'chaos',
        onSearchQueryChange,
        hasSearchQuery: true,
        llmLoading: false,
        onRunAiSearch,
        searchLoading: true,
        searchError: 'Search broke',
        isDragging: true,
        onDragEnter: vi.fn(),
        onDragLeave: vi.fn(),
        onDragOver: vi.fn(),
        onDrop,
        onChooseFiles,
        uploadProgress: 55,
        uploadMessage: 'uploading',
        uploadErrors: ['bad.png: nope'],
        total: 5,
        pendingCount: 2,
        searchMode: 'llm'
      })
    )

    fireEvent.change(screen.getByPlaceholderText('Describe the vibe, joke, or situation'), {
      target: { value: 'new query' }
    })
    expect(onSearchQueryChange).toHaveBeenCalledWith('new query')

    fireEvent.click(screen.getByText('Not finding it? Try AI search'))
    expect(onRunAiSearch).toHaveBeenCalledTimes(1)

    const input = screen.getByLabelText('Choose files')
    const files = [new File(['a'], 'ok.png', { type: 'image/png' })]
    fireEvent.change(input, { target: { files } })
    expect(onChooseFiles).toHaveBeenCalledWith(files)

    const dropzone = screen.getByText('Upload static memes').closest('section')
    fireEvent.drop(dropzone, { dataTransfer: { files: [] } })
    expect(onDrop).toHaveBeenCalled()

    expect(screen.getByText('Search broke')).toBeTruthy()
    expect(screen.getByText('bad.png: nope')).toBeTruthy()
    expect(screen.getByText('AI results')).toBeTruthy()
    expect(screen.getByLabelText('Upload progress').firstElementChild.style.width).toBe('55%')
  })

  it('renders duplicate upload error messages without duplicate React key warnings', () => {
    const errorSpy = vi.spyOn(console, 'error').mockImplementation(() => {})
    try {
      render(
        createElement(Sidebar, {
          searchQuery: '',
          onSearchQueryChange: vi.fn(),
          hasSearchQuery: false,
          llmLoading: false,
          onRunAiSearch: vi.fn(),
          searchLoading: false,
          searchError: '',
          isDragging: false,
          onDragEnter: vi.fn(),
          onDragLeave: vi.fn(),
          onDragOver: vi.fn(),
          onDrop: vi.fn(),
          onChooseFiles: vi.fn(),
          uploadProgress: 0,
          uploadMessage: '',
          uploadErrors: ['upload: Unsupported file type', 'upload: Unsupported file type'],
          total: 0,
          pendingCount: 0,
          searchMode: 'gallery'
        })
      )

      expect(screen.getAllByText('upload: Unsupported file type')).toHaveLength(2)
      expect(errorSpy).not.toHaveBeenCalled()
    } finally {
      errorSpy.mockRestore()
    }
  })
})

describe('MemeGrid', () => {
  it('renders cards, pending banner and pager callbacks', () => {
    const onPreviousPage = vi.fn()
    const onNextPage = vi.fn()
    const onOpenDetail = vi.fn()
    const onSortChange = vi.fn()
    const meme = { id: 7, filename: 'x.png', description: 'desc', analysis_status: 'done', tags: ['a'] }

    render(
      createElement(MemeGrid, {
        hasSearchQuery: false,
        searchResults: [],
        searchQuery: '',
        memes: [meme],
        pendingCount: 1,
        collectionError: '',
        shownMemes: [meme],
        searchLoading: false,
        page: 2,
        totalPages: 3,
        sortOption: 'uploaded_at_desc',
        sortLabel: 'Newest uploads',
        sortOptions: [
          { value: 'uploaded_at_desc', label: 'Newest uploads' },
          { value: 'filename_asc', label: 'Filename' }
        ],
        onSortChange,
        onPreviousPage,
        onNextPage,
        onOpenDetail
      })
    )

    fireEvent.click(screen.getByText('x.png'))
    expect(onOpenDetail).toHaveBeenCalledWith(meme)

    fireEvent.click(screen.getByText('Previous'))
    fireEvent.click(screen.getByText('Next'))
    expect(onPreviousPage).toHaveBeenCalledTimes(1)
    expect(onNextPage).toHaveBeenCalledTimes(1)

    fireEvent.change(screen.getByLabelText('Sort gallery'), {
      target: { value: 'filename_asc' }
    })
    expect(onSortChange).toHaveBeenCalledWith('filename_asc')

    expect(screen.getByText(/worker analysis/)).toBeTruthy()
  })

  it('renders search empty state', () => {
    render(
      createElement(MemeGrid, {
        hasSearchQuery: true,
        searchResults: [],
        searchQuery: 'weird',
        memes: [],
        pendingCount: 0,
        collectionError: 'Could not load memes.',
        shownMemes: [],
        searchLoading: false,
        page: 1,
        totalPages: 1,
        sortOption: 'uploaded_at_desc',
        sortLabel: 'Newest uploads',
        sortOptions: [{ value: 'uploaded_at_desc', label: 'Newest uploads' }],
        onSortChange: vi.fn(),
        onPreviousPage: vi.fn(),
        onNextPage: vi.fn(),
        onOpenDetail: vi.fn()
      })
    )

    expect(screen.getByText('No matches yet')).toBeTruthy()
    expect(screen.getByText('Could not load memes.')).toBeTruthy()
  })
})

describe('MemeDetailModal', () => {
  it('does not render when no detail id exists', () => {
    render(
      createElement(MemeDetailModal, {
        detailId: null,
        detail: null,
        detailLoading: false,
        detailError: '',
        onClose: vi.fn(),
        onDelete: vi.fn()
      })
    )

    expect(screen.queryByText('Meme detail')).toBeNull()
  })

  it('shows the image and placeholders while the details are still loading', () => {
    render(
      createElement(MemeDetailModal, {
        detailId: 9,
        detail: null,
        detailLoading: true,
        detailSaving: false,
        detailError: '',
        onClose: vi.fn(),
        onSave: vi.fn(),
        onDelete: vi.fn()
      })
    )

    expect(screen.getByRole('dialog', { name: 'Meme detail' })).toBeTruthy()
    expect(screen.getByAltText('Selected meme').getAttribute('src')).toBe('/api/memes/9/image')
    expect(screen.getByText('Loading...')).toBeTruthy()
    expect(screen.getByText('Loading metadata...')).toBeTruthy()
  })

  it('renders details and requires confirmation before deleting', () => {
    const onClose = vi.fn()
    const onDelete = vi.fn()

    render(
      createElement(MemeDetailModal, {
        detailId: 9,
        detail: {
          filename: 'focus.png',
          analysis_status: 'error',
          analysis_error: 'broken analysis',
          mime_type: 'image/png',
          description: '',
          why_funny: '',
          references: '',
          use_cases: '',
          tags: []
        },
        detailLoading: true,
        detailError: 'detail failed',
        onClose,
        onDelete
      })
    )

    // First click only arms the confirmation; the destructive call must not fire yet.
    fireEvent.click(screen.getByText('Delete meme'))
    expect(onDelete).not.toHaveBeenCalled()
    fireEvent.click(screen.getByText('Delete permanently'))
    expect(onDelete).toHaveBeenCalledWith(9)

    fireEvent.click(screen.getByText('Close'))
    expect(onClose).toHaveBeenCalled()

    expect(screen.getByText('broken analysis')).toBeTruthy()
    expect(screen.getByText('No tags yet.')).toBeTruthy()
  })

  it('cancels a pending delete without calling onDelete', () => {
    const onDelete = vi.fn()

    render(
      createElement(MemeDetailModal, {
        detailId: 9,
        detail: {
          filename: 'focus.png',
          analysis_status: 'done',
          analysis_error: null,
          mime_type: 'image/png',
          description: '',
          why_funny: '',
          references: '',
          use_cases: '',
          tags: []
        },
        detailLoading: false,
        detailError: '',
        onClose: vi.fn(),
        onDelete
      })
    )

    fireEvent.click(screen.getByText('Delete meme'))
    fireEvent.click(screen.getByText('Keep meme'))
    expect(onDelete).not.toHaveBeenCalled()
    expect(screen.getByText('Delete meme')).toBeTruthy()
  })

  it('blocks a new draft and every delete button while a request is in flight', () => {
    const show = (detailSaving) =>
      createElement(MemeDetailModal, {
        detailId: 9,
        detail: { filename: 'focus.png', tags: [] },
        detailLoading: false,
        detailSaving,
        detailError: '',
        onClose: vi.fn(),
        onSave: vi.fn(),
        onDelete: vi.fn()
      })
    const { rerender } = render(show(true))
    expect(screen.getByText('Delete meme').disabled).toBe(true)
    expect(screen.getByText('Edit fields').disabled).toBe(true)

    rerender(show(false))
    expect(screen.getByText('Edit fields').disabled).toBe(false)
    fireEvent.click(screen.getByText('Delete meme'))
    expect(screen.getByText('Delete permanently').disabled).toBe(false)

    rerender(show(true))
    expect(screen.getByText('Delete permanently').disabled).toBe(true)
    expect(screen.getByText('Keep meme').disabled).toBe(true)
  })

  it.each([
    ['load', { detailLoading: true }],
    ['could not be loaded', { detailLoadError: 'Load broke.' }]
  ])('starts no draft from a card whose details %s', (_case, state) => {
    const show = (props) =>
      createElement(MemeDetailModal, {
        detailId: 9,
        detail: { filename: 'focus.png', description: 'old card text', tags: [] },
        detailLoading: false,
        detailLoadError: '',
        detailSaving: false,
        detailError: '',
        onClose: vi.fn(),
        onRetryLoad: vi.fn(),
        onSave: vi.fn(),
        onDelete: vi.fn(),
        ...props
      })
    const { rerender } = render(show(state))
    expect(screen.getByText('Edit fields').disabled).toBe(true)
    expect(screen.getByText('Delete meme').disabled).toBe(false)

    rerender(show({}))
    expect(screen.getByText('Edit fields').disabled).toBe(false)
    expect(screen.queryByText('Try again')).toBeNull()
  })

  it('closes when the Escape key is pressed', () => {
    const onClose = vi.fn()

    render(
      createElement(MemeDetailModal, {
        detailId: 9,
        detail: {
          filename: 'focus.png',
          analysis_status: 'done',
          analysis_error: null,
          mime_type: 'image/png',
          description: '',
          why_funny: '',
          references: '',
          use_cases: '',
          tags: []
        },
        detailLoading: false,
        detailError: '',
        onClose,
        onDelete: vi.fn()
      })
    )

    fireEvent.keyDown(document, { key: 'Escape' })
    expect(onClose).toHaveBeenCalledTimes(1)
  })

  it('edits metadata, saves trimmed values, and closes on backdrop click', async () => {
    const onClose = vi.fn()
    const onDelete = vi.fn()
    const onSave = vi.fn().mockResolvedValue({})

    render(
      createElement(MemeDetailModal, {
        detailId: 5,
        detail: {
          filename: 'edit.png',
          analysis_status: 'done',
          analysis_error: null,
          mime_type: 'image/png',
          description: 'old desc',
          why_funny: 'old joke',
          references: 'old ref',
          use_cases: 'old use',
          tags: ['old']
        },
        detailLoading: false,
        detailSaving: false,
        detailError: '',
        onClose,
        onSave,
        onDelete
      })
    )

    fireEvent.click(screen.getByText('Edit fields'))
    fireEvent.change(screen.getByLabelText('Description'), {
      target: { value: '  new desc  ' }
    })
    fireEvent.change(screen.getByLabelText('Why it is funny'), {
      target: { value: '  still funny  ' }
    })
    fireEvent.change(screen.getByLabelText('References'), {
      target: { value: '  forum lore  ' }
    })
    fireEvent.change(screen.getByLabelText('Use cases'), {
      target: { value: '  replies  ' }
    })
    fireEvent.change(screen.getByLabelText('Comma-separated tags'), {
      target: { value: ' wow, neat ' }
    })

    await act(async () => {
      fireEvent.click(screen.getByText('Save metadata'))
    })

    expect(onSave).toHaveBeenCalledWith({
      description: 'new desc',
      why_funny: 'still funny',
      references: 'forum lore',
      use_cases: 'replies',
      tags: ['wow', 'neat']
    })
    expect(screen.queryByText('Save metadata')).toBeNull()

    fireEvent.click(document.querySelector('.modal'))
    expect(onClose).toHaveBeenCalledTimes(1)
  })

  it('keeps edits visible after a failed save and lets the user cancel them', async () => {
    const onSave = vi.fn().mockRejectedValue(new Error('Save failed.'))

    render(
      createElement(MemeDetailModal, {
        detailId: 6,
        detail: {
          filename: 'retry.png',
          analysis_status: 'done',
          analysis_error: null,
          mime_type: 'image/png',
          description: 'seed text',
          why_funny: '',
          references: '',
          use_cases: '',
          tags: []
        },
        detailLoading: false,
        detailSaving: false,
        detailError: 'Parent error',
        onClose: vi.fn(),
        onSave,
        onDelete: vi.fn()
      })
    )

    fireEvent.click(screen.getByText('Edit fields'))
    fireEvent.change(screen.getByLabelText('Description'), {
      target: { value: 'draft text' }
    })

    await act(async () => {
      fireEvent.click(screen.getByText('Save metadata'))
    })

    expect(onSave).toHaveBeenCalledTimes(1)
    expect(screen.getByDisplayValue('draft text')).toBeTruthy()
    expect(screen.getByText('Parent error')).toBeTruthy()

    fireEvent.click(screen.getByText('Cancel changes'))
    expect(screen.queryByText('Save metadata')).toBeNull()
    expect(screen.getByText('seed text')).toBeTruthy()
  })

  it('starts a draft from the latest details and keeps it when the details change again', () => {
    const show = (detail) =>
      createElement(MemeDetailModal, {
        detailId: 1,
        detail,
        detailLoading: false,
        detailSaving: false,
        detailError: '',
        onClose: vi.fn(),
        onSave: vi.fn(),
        onDelete: vi.fn()
      })
    const { rerender } = render(show(null))
    rerender(show({ description: 'arrived later', tags: ['cat'] }))

    fireEvent.click(screen.getByText('Edit fields'))
    const description = screen.getByLabelText('Description')
    expect(description.value).toBe('arrived later')
    expect(screen.getByLabelText('Comma-separated tags').value).toBe('cat')

    fireEvent.change(description, { target: { value: 'my draft' } })
    rerender(show({ description: 'late analysis', tags: [] }))
    expect(screen.getByLabelText('Description').value).toBe('my draft')
  })

  it('asks for a new delete confirmation when detail id changes', () => {
    const onDelete = vi.fn()
    const show = (detailId) =>
      createElement(MemeDetailModal, {
        detailId,
        detail: { filename: `${detailId}.png`, tags: [] },
        detailLoading: false,
        detailSaving: false,
        detailError: '',
        onClose: vi.fn(),
        onSave: vi.fn(),
        onDelete
      })
    const { rerender } = render(show(1))
    fireEvent.click(screen.getByText('Delete meme'))
    expect(screen.getByText('Delete permanently')).toBeTruthy()

    rerender(show(2))
    expect(screen.queryByText('Delete permanently')).toBeNull()
    expect(onDelete).not.toHaveBeenCalled()
  })

  it('resets edit mode and shows the next meme when detail id changes', () => {
    const { rerender } = render(
      createElement(MemeDetailModal, {
        detailId: 1,
        detail: {
          filename: 'first.png',
          analysis_status: 'done',
          analysis_error: null,
          mime_type: 'image/png',
          description: 'first description',
          why_funny: '',
          references: '',
          use_cases: '',
          tags: []
        },
        detailLoading: false,
        detailSaving: false,
        detailError: '',
        onClose: vi.fn(),
        onSave: vi.fn(),
        onDelete: vi.fn()
      })
    )

    fireEvent.click(screen.getByText('Edit fields'))
    fireEvent.change(screen.getByLabelText('Description'), {
      target: { value: 'draft for first meme' }
    })

    rerender(
      createElement(MemeDetailModal, {
        detailId: 2,
        detail: {
          filename: 'second.png',
          analysis_status: 'done',
          analysis_error: null,
          mime_type: 'image/png',
          description: 'second description',
          why_funny: '',
          references: '',
          use_cases: '',
          tags: []
        },
        detailLoading: false,
        detailSaving: false,
        detailError: '',
        onClose: vi.fn(),
        onSave: vi.fn(),
        onDelete: vi.fn()
      })
    )

    expect(screen.queryByText('Save metadata')).toBeNull()
    expect(screen.getByText('second description')).toBeTruthy()
    expect(screen.queryByDisplayValue('draft for first meme')).toBeNull()
  })
})
