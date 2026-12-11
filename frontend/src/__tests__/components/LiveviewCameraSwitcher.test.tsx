import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { act, fireEvent, render as rtlRender, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider, useQuery } from '@tanstack/react-query';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { http, HttpResponse } from 'msw';
import { server } from '../mocks/server';
import { createTestQueryClient, render } from '../utils';
import { LiveviewCameraSwitcher } from '../../components/LiveviewCameraSwitcher';
import { EmbeddedCameraViewer } from '../../components/EmbeddedCameraViewer';
import { CameraWall } from '../../components/CameraWall';
import { CameraPage } from '../../pages/CameraPage';
import { ToastProvider } from '../../contexts/ToastContext';
import { ThemeProvider } from '../../contexts/ThemeContext';
import { AuthProvider } from '../../contexts/AuthContext';
import { EmbeddedCameraProvider } from '../../contexts/EmbeddedCameraContext';
import type { PrinterStatus } from '../../api/client';

let canControl = true;
vi.mock('../../contexts/AuthContext', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../contexts/AuthContext')>();
  return {
    ...actual,
    useAuth: () => ({
      hasPermission: (p: string) => (p === 'printers:control' ? canControl : true),
      hasAnyPermission: () => true,
      authEnabled: false,
      user: null,
      loading: false,
    }),
  };
});

describe('LiveviewCameraSwitcher (#3870)', () => {
  const originalIntersectionObserver = globalThis.IntersectionObserver;

  beforeEach(() => {
    canControl = true;
  });

  afterEach(() => {
    globalThis.IntersectionObserver = originalIntersectionObserver;
    vi.restoreAllMocks();
  });

  it('stays hidden when fewer than two liveview cameras are supported', () => {
    const { rerender } = render(
      <LiveviewCameraSwitcher printerId={1} connected={true} currentCamera={null} supportedCameras={[]} />
    );
    expect(screen.queryByRole('group', { name: 'Liveview camera' })).toBeNull();

    rerender(
      <LiveviewCameraSwitcher printerId={1} connected={true} currentCamera={4} supportedCameras={[4]} />
    );
    expect(screen.queryByRole('group', { name: 'Liveview camera' })).toBeNull();

    rerender(
      <LiveviewCameraSwitcher printerId={1} connected={true} currentCamera={null} supportedCameras={undefined} />
    );
    expect(screen.queryByRole('group', { name: 'Liveview camera' })).toBeNull();
  });

  it('renders Chamber and Birdseye in sorted order and falls back cleanly for future IDs', () => {
    render(
      <LiveviewCameraSwitcher
        printerId={1}
        connected={true}
        currentCamera={4}
        supportedCameras={[5, 4, 7]}
      />
    );

    const group = screen.getByRole('group', { name: 'Liveview camera' });
    const buttons = Array.from(group.querySelectorAll('button'));
    expect(buttons.map((b) => b.textContent)).toEqual(['Chamber', 'Birdseye', 'Camera 7']);
    expect(buttons[0]).toHaveAttribute('aria-pressed', 'true');
    expect(buttons[1]).toHaveAttribute('aria-pressed', 'false');
    for (const button of buttons) {
      expect(button.className).toContain('whitespace-nowrap');
    }
  });

  it('renders compact icon-only buttons for tile variant with accessible labels and tooltips', () => {
    render(
      <LiveviewCameraSwitcher
        printerId={1}
        connected={true}
        currentCamera={4}
        supportedCameras={[5, 4, 7]}
        variant="tile"
      />
    );

    const noticeText =
      'Switching cameras changes the active live stream on the printer for all viewers, including Bambu Studio and Bambu Handy.';
    const group = screen.getByRole('group', { name: 'Liveview camera' });
    const buttons = Array.from(group.querySelectorAll('button'));
    expect(buttons).toHaveLength(3);
    for (const button of buttons) {
      expect(button.textContent).toBe('');
      expect(button.className).toContain('whitespace-nowrap');
    }
    expect(screen.getByRole('button', { name: 'Chamber' })).toHaveAttribute('title', `Chamber — ${noticeText}`);
    expect(screen.getByRole('button', { name: 'Birdseye' })).toHaveAttribute('title', `Birdseye — ${noticeText}`);
    expect(screen.getByRole('button', { name: 'Camera 7' })).toHaveAttribute('title', `Camera 7 — ${noticeText}`);
    // Tile variant omits the separate info popover button
    expect(screen.queryByRole('button', { name: 'About camera switching' })).toBeNull();
  });

  it('syncs active state when currentCamera updates externally', () => {
    const { rerender } = render(
      <LiveviewCameraSwitcher printerId={1} connected={true} currentCamera={4} supportedCameras={[5, 4]} />
    );

    expect(screen.getByRole('button', { name: 'Chamber' })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByRole('button', { name: 'Birdseye' })).toHaveAttribute('aria-pressed', 'false');

    rerender(
      <LiveviewCameraSwitcher printerId={1} connected={true} currentCamera={5} supportedCameras={[5, 4]} />
    );

    expect(screen.getByRole('button', { name: 'Chamber' })).toHaveAttribute('aria-pressed', 'false');
    expect(screen.getByRole('button', { name: 'Birdseye' })).toHaveAttribute('aria-pressed', 'true');
  });

  it('posts camera switch request, shows loading state, and skips clicking already-active camera', async () => {
    const user = userEvent.setup();
    const received: Array<{ camera_id: number }> = [];
    let resolvePost!: () => void;

    server.use(
      http.post('/api/v1/printers/:id/camera/liveview', async ({ request }) => {
        const body = (await request.json()) as { camera_id: number };
        received.push(body);
        await new Promise<void>((resolve) => {
          resolvePost = resolve;
        });
        return HttpResponse.json({ success: true, camera_id: body.camera_id, message: 'ok' });
      })
    );

    const onSwitched = vi.fn();
    render(
      <LiveviewCameraSwitcher
        printerId={7}
        connected={true}
        currentCamera={4}
        supportedCameras={[5, 4]}
        onSwitched={onSwitched}
      />
    );

    // Clicking already-active camera does not call the API
    await user.click(screen.getByRole('button', { name: 'Chamber' }));
    expect(received).toEqual([]);

    // Clicking Birdseye sends POST and enters loading state
    const clickPromise = user.click(screen.getByRole('button', { name: 'Birdseye' }));
    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Birdseye' })).toHaveAttribute('aria-busy', 'true');
      expect(screen.getByRole('button', { name: 'Chamber' })).toBeDisabled();
    });

    resolvePost();
    await clickPromise;

    await waitFor(() => {
      expect(received).toEqual([{ camera_id: 5 }]);
      expect(onSwitched).toHaveBeenCalledWith(5);
      expect(screen.getByRole('button', { name: 'Birdseye' })).not.toHaveAttribute('aria-busy');
    });
  });

  it('optimistically updates printerStatus cache without immediate invalidation on success', async () => {
    const user = userEvent.setup();
    let resolvePost!: () => void;

    server.use(
      http.post('/api/v1/printers/:id/camera/liveview', async ({ request }) => {
        const body = (await request.json()) as { camera_id: number };
        await new Promise<void>((resolve) => {
          resolvePost = resolve;
        });
        return HttpResponse.json({ success: true, camera_id: body.camera_id, message: 'ok' });
      })
    );

    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false, gcTime: Infinity }, mutations: { retry: false } },
    });
    const initialStatus = {
      id: 7,
      name: 'H3C',
      connected: true,
      state: 'IDLE',
      current_liveview: 4,
      support_liveview_cams: [4, 5],
    } as PrinterStatus;
    queryClient.setQueryData(['printerStatus', 7], initialStatus);
    const invalidateSpy = vi.spyOn(queryClient, 'invalidateQueries');

    function CachedSwitcher() {
      const { data } = useQuery<PrinterStatus>({
        queryKey: ['printerStatus', 7],
        queryFn: () => Promise.resolve(initialStatus),
        enabled: false,
      });
      return (
        <LiveviewCameraSwitcher
          printerId={7}
          connected={true}
          currentCamera={data?.current_liveview}
          supportedCameras={data?.support_liveview_cams}
        />
      );
    }

    rtlRender(
      <QueryClientProvider client={queryClient}>
        <ToastProvider>
          <CachedSwitcher />
        </ToastProvider>
      </QueryClientProvider>
    );

    expect(screen.getByRole('button', { name: 'Chamber' })).toHaveAttribute('aria-pressed', 'true');
    const clickPromise = user.click(screen.getByRole('button', { name: 'Birdseye' }));

    // Cache and active UI state update optimistically while POST is still in flight
    await waitFor(() => {
      expect(queryClient.getQueryData<PrinterStatus>(['printerStatus', 7])?.current_liveview).toBe(5);
      expect(screen.getByRole('button', { name: 'Birdseye' })).toHaveAttribute('aria-pressed', 'true');
    });

    resolvePost();
    await clickPromise;

    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Birdseye' })).not.toHaveAttribute('aria-busy');
    });
    expect(queryClient.getQueryData<PrinterStatus>(['printerStatus', 7])?.current_liveview).toBe(5);
    expect(screen.getByRole('button', { name: 'Birdseye' })).toHaveAttribute('aria-pressed', 'true');
    expect(invalidateSpy).not.toHaveBeenCalled();
  });

  it('rolls back optimistic printerStatus update and shows error toast when switch fails', async () => {
    const user = userEvent.setup();

    server.use(
      http.post('/api/v1/printers/:id/camera/liveview', () =>
        HttpResponse.json({ detail: 'Printer rejected switch' }, { status: 500 })
      )
    );

    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false, gcTime: Infinity }, mutations: { retry: false } },
    });
    const initialStatus = {
      id: 7,
      name: 'H3C',
      connected: true,
      state: 'IDLE',
      current_liveview: 4,
      support_liveview_cams: [4, 5],
    } as PrinterStatus;
    queryClient.setQueryData(['printerStatus', 7], initialStatus);

    function CachedSwitcher() {
      const { data } = useQuery<PrinterStatus>({
        queryKey: ['printerStatus', 7],
        queryFn: () => Promise.resolve(initialStatus),
        enabled: false,
      });
      return (
        <LiveviewCameraSwitcher
          printerId={7}
          connected={true}
          currentCamera={data?.current_liveview}
          supportedCameras={data?.support_liveview_cams}
        />
      );
    }

    rtlRender(
      <QueryClientProvider client={queryClient}>
        <ToastProvider>
          <CachedSwitcher />
        </ToastProvider>
      </QueryClientProvider>
    );

    await user.click(screen.getByRole('button', { name: 'Birdseye' }));

    await waitFor(() => {
      expect(screen.getByText('Printer rejected switch')).toBeInTheDocument();
    });
    expect(queryClient.getQueryData<PrinterStatus>(['printerStatus', 7])?.current_liveview).toBe(4);
    expect(screen.getByRole('button', { name: 'Chamber' })).toHaveAttribute('aria-pressed', 'true');
  });

  it('displays the shared-camera notice with accessible disclosure semantics and dismisses on Escape', async () => {
    const user = userEvent.setup();
    render(
      <LiveviewCameraSwitcher
        printerId={1}
        connected={true}
        currentCamera={4}
        supportedCameras={[5, 4]}
        variant="overlay"
      />
    );

    const noticeText =
      'Switching cameras changes the active live stream on the printer for all viewers, including Bambu Studio and Bambu Handy.';
    expect(screen.getByRole('group', { name: 'Liveview camera' })).toHaveAttribute('title', noticeText);

    const infoButton = screen.getByRole('button', { name: 'About camera switching' });
    expect(infoButton).toHaveAttribute('aria-expanded', 'false');
    const controlsId = infoButton.getAttribute('aria-controls');
    expect(controlsId).toBeTruthy();

    await user.click(infoButton);
    expect(infoButton).toHaveAttribute('aria-expanded', 'true');
    const note = screen.getByRole('note');
    expect(note).toHaveTextContent(noticeText);
    expect(note).toHaveAttribute('id', controlsId);
    expect(note.className).toContain('w-48');

    await user.keyboard('{Escape}');
    expect(screen.queryByRole('note')).toBeNull();
    expect(infoButton).toHaveAttribute('aria-expanded', 'false');
  });

  it('disables controls when user lacks printers:control permission or printer is disconnected', () => {
    canControl = false;
    const { rerender } = render(
      <LiveviewCameraSwitcher printerId={1} connected={true} currentCamera={4} supportedCameras={[5, 4]} />
    );

    expect(screen.getByRole('button', { name: 'Birdseye' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Birdseye' })).toHaveAttribute(
      'title',
      'You do not have permission to control printers'
    );

    canControl = true;
    rerender(
      <LiveviewCameraSwitcher printerId={1} connected={false} currentCamera={4} supportedCameras={[5, 4]} />
    );
    expect(screen.getByRole('button', { name: 'Birdseye' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Birdseye' })).toHaveAttribute('title', 'Printer is disconnected');
  });

  it('renders inside EmbeddedCameraViewer, stops touchStart propagation, and hides when external camera is enabled', async () => {
    localStorage.clear();
    server.use(
      http.get('/api/v1/printers/:id', () =>
        HttpResponse.json({ id: 7, name: 'H3C', model: 'H3C', external_camera_enabled: false })
      ),
      http.get('/api/v1/printers/:id/status', () =>
        HttpResponse.json({
          id: 7,
          name: 'H3C',
          connected: true,
          state: 'IDLE',
          chamber_light: false,
          current_liveview: 4,
          support_liveview_cams: [4, 5],
        })
      ),
      http.get('/api/v1/printers/:id/camera/status', () =>
        HttpResponse.json({ active: true, stalled: false })
      ),
      http.post('/api/v1/printers/:id/camera/stop', () => HttpResponse.json({ success: true }))
    );

    const { unmount } = render(<EmbeddedCameraViewer printerId={7} printerName="H3C" onClose={() => {}} />);

    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Chamber' })).toHaveAttribute('aria-pressed', 'true');
      expect(screen.getByRole('button', { name: 'Birdseye' })).toBeInTheDocument();
    });

    // Zoom in, then touch the overlay switcher: touchStart must not bubble to videoArea's pan handler
    fireEvent.click(screen.getByTitle(/zoom in/i));
    const img = screen.getByAltText('Camera stream') as HTMLImageElement;
    expect(img.style.cursor).toBe('grab');

    const birdseyeBtn = screen.getByRole('button', { name: 'Birdseye' });
    fireEvent.touchStart(birdseyeBtn, { touches: [{ clientX: 10, clientY: 10 }] });
    expect(img.style.cursor).toBe('grab');

    // Sanity check: touching the zoomed image itself DOES trigger panning
    fireEvent.touchStart(img, { touches: [{ clientX: 10, clientY: 10 }] });
    expect(img.style.cursor).toBe('grabbing');

    unmount();

    // External camera enabled -> hides Bambu internal switcher
    server.use(
      http.get('/api/v1/printers/:id', () =>
        HttpResponse.json({ id: 8, name: 'H3C Ext', model: 'H3C', external_camera_enabled: true })
      ),
      http.get('/api/v1/printers/:id/status', () =>
        HttpResponse.json({
          id: 8,
          name: 'H3C Ext',
          connected: true,
          state: 'IDLE',
          chamber_light: false,
          current_liveview: 4,
          support_liveview_cams: [4, 5],
        })
      )
    );

    render(<EmbeddedCameraViewer printerId={8} printerName="H3C Ext" onClose={() => {}} />);
    await waitFor(() => {
      expect(screen.getByText('H3C Ext')).toBeInTheDocument();
    });
    expect(screen.queryByRole('group', { name: 'Liveview camera' })).toBeNull();
  });

  it('refreshes CameraWall tile snapshot after switching liveview camera in snapshot mode', async () => {
    class ImmediateIntersectionObserver {
      callback: IntersectionObserverCallback;
      constructor(cb: IntersectionObserverCallback) {
        this.callback = cb;
      }
      observe = (target: Element) => {
        this.callback(
          [{ target, isIntersecting: true } as IntersectionObserverEntry],
          this as unknown as IntersectionObserver
        );
      };
      unobserve = vi.fn();
      disconnect = vi.fn();
      root = null;
      rootMargin = '';
      thresholds = [];
      takeRecords = () => [];
    }
    globalThis.IntersectionObserver = ImmediateIntersectionObserver as unknown as typeof IntersectionObserver;

    server.use(
      http.post('/api/v1/printers/:id/camera/liveview', async ({ request }) => {
        const body = (await request.json()) as { camera_id: number };
        return HttpResponse.json({ success: true, camera_id: body.camera_id, message: 'ok' });
      }),
      http.post('/api/v1/printers/:id/camera/stop', () => HttpResponse.json({ success: true }))
    );

    render(
      <CameraWall
        printers={[{ id: 9, name: 'H3C-Wall' }]}
        maxLive={0}
        snapshotIntervalSec={60}
        statusMode="compact"
        showControls={true}
        controlsMode="always"
        statuses={
          new Map([
            [
              9,
              {
                connected: true,
                state: 'IDLE',
                chamber_light: false,
                current_liveview: 4,
                support_liveview_cams: [4, 5],
              },
            ],
          ])
        }
        onChangeMaxLive={() => {}}
        onChangeSnapshotIntervalSec={() => {}}
        onChangeStatusMode={() => {}}
      />
    );

    const img = await waitFor(() => {
      const el = screen.getByAltText('H3C-Wall') as HTMLImageElement;
      expect(el.getAttribute('src') || '').toContain('/api/v1/printers/9/camera/snapshot');
      return el;
    });
    const initialSrc = img.getAttribute('src');

    fireEvent.click(screen.getByRole('button', { name: 'Birdseye' }));

    await waitFor(
      () => {
        const updatedSrc = screen.getByAltText('H3C-Wall').getAttribute('src');
        expect(updatedSrc).toContain('/api/v1/printers/9/camera/snapshot');
        expect(updatedSrc).not.toBe(initialSrc);
      },
      { timeout: 2500 }
    );
  });

  it('refreshes CameraPage snapshot after camera switch and cancels pending refresh on mode switch', async () => {
    server.use(
      http.get('/api/v1/printers/:id', () =>
        HttpResponse.json({ id: 12, name: 'H3C-Page', model: 'H3C', external_camera_enabled: false })
      ),
      http.get('/api/v1/printers/:id/status', () =>
        HttpResponse.json({
          id: 12,
          name: 'H3C-Page',
          connected: true,
          state: 'IDLE',
          chamber_light: false,
          current_liveview: 4,
          support_liveview_cams: [4, 5],
        })
      ),
      http.get('/api/v1/printers/:id/camera/status', () =>
        HttpResponse.json({ active: true, stalled: false })
      ),
      http.post('/api/v1/printers/:id/camera/stop', () => HttpResponse.json({ success: true })),
      http.post('/api/v1/printers/:id/camera/liveview', async ({ request }) => {
        const body = (await request.json()) as { camera_id: number };
        return HttpResponse.json({ success: true, camera_id: body.camera_id, message: 'ok' });
      })
    );

    const queryClient = createTestQueryClient();
    rtlRender(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter initialEntries={['/cameras/12']}>
          <AuthProvider>
            <ThemeProvider>
              <ToastProvider>
                <EmbeddedCameraProvider>
                  <Routes>
                    <Route path="/cameras/:printerId" element={<CameraPage />} />
                  </Routes>
                </EmbeddedCameraProvider>
              </ToastProvider>
            </ThemeProvider>
          </AuthProvider>
        </MemoryRouter>
      </QueryClientProvider>
    );

    // Wait for stream img and mark it loaded so mode toggle is enabled
    const streamImg = await waitFor(() => {
      const el = document.querySelector('img') as HTMLImageElement | null;
      expect(el?.getAttribute('src') || '').toContain('/camera/stream');
      return el!;
    });
    await act(async () => {
      streamImg.dispatchEvent(new Event('load'));
    });

    // Switch to Snapshot mode
    fireEvent.click(screen.getByRole('button', { name: 'Snapshot' }));
    const snapImg = await waitFor(() => {
      const el = document.querySelector('img') as HTMLImageElement | null;
      expect(el?.getAttribute('src') || '').toContain('/camera/snapshot');
      return el!;
    });
    await act(async () => {
      snapImg.dispatchEvent(new Event('load'));
    });
    const firstSnapSrc = snapImg.getAttribute('src');

    // Switch liveview camera -> snapshot should refresh after ~800ms
    fireEvent.click(screen.getByRole('button', { name: 'Birdseye' }));

    await waitFor(
      () => {
        const nextSrc = document.querySelector('img')?.getAttribute('src') || '';
        expect(nextSrc).toContain('/camera/snapshot');
        expect(nextSrc).not.toBe(firstSnapSrc);
      },
      { timeout: 2500 }
    );

    // Mark refreshed snapshot loaded, trigger another switch, then immediately switch back to Live
    const secondSnapImg = document.querySelector('img') as HTMLImageElement;
    await act(async () => {
      secondSnapImg.dispatchEvent(new Event('load'));
    });
    fireEvent.click(screen.getByRole('button', { name: 'Chamber' }));
    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Chamber' })).toHaveAttribute('aria-pressed', 'true');
    });
    fireEvent.click(screen.getByRole('button', { name: 'Live' }));

    const liveSrcAfterSwitch = await waitFor(() => {
      const src = document.querySelector('img')?.getAttribute('src') || '';
      expect(src).toContain('/camera/stream');
      return src;
    });

    // Wait past 800ms to confirm the cancelled snapshot timer does not re-key the live stream
    await new Promise((r) => setTimeout(r, 950));
    expect(document.querySelector('img')?.getAttribute('src')).toBe(liveSrcAfterSwitch);
  });
});
