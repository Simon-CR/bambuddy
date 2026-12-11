import { useState, useMemo, useRef, useEffect, useId } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Video, Eye, Camera, Loader2, Info } from 'lucide-react';
import { api, type PrinterStatus } from '../api/client';
import { useAuth } from '../contexts/AuthContext';
import { useToast } from '../contexts/ToastContext';

export const LIVEVIEW_CAMERA_CHAMBER = 4;
export const LIVEVIEW_CAMERA_BIRDSEYE = 5;

export interface LiveviewCameraSwitcherProps {
  printerId: number;
  connected: boolean;
  currentCamera?: number | null;
  supportedCameras?: number[] | null;
  variant?: 'header' | 'overlay' | 'tile';
  onSwitched?: (cameraId: number) => void;
}

function normalizeCameras(cams?: number[] | null): number[] {
  if (!Array.isArray(cams)) return [];
  const valid = new Set<number>();
  for (const c of cams) {
    if (typeof c === 'number' && Number.isInteger(c)) {
      valid.add(c);
    }
  }
  return Array.from(valid).sort((a, b) => a - b);
}

/**
 * Segmented liveview camera switcher for multi-camera printers (e.g. H3C/P3C
 * Chamber vs. Birdseye, #3870). Hidden whenever the printer reports fewer than
 * two liveview cameras so single-camera models stay completely unaffected.
 */
export function LiveviewCameraSwitcher({
  printerId,
  connected,
  currentCamera,
  supportedCameras,
  variant = 'header',
  onSwitched,
}: LiveviewCameraSwitcherProps) {
  const { t } = useTranslation();
  const { hasPermission } = useAuth();
  const { showToast } = useToast();
  const queryClient = useQueryClient();

  const [pendingCameraId, setPendingCameraId] = useState<number | null>(null);
  const [showNotice, setShowNotice] = useState(false);
  const noticeRef = useRef<HTMLDivElement>(null);
  const noticeId = useId();

  const cameras = useMemo(() => normalizeCameras(supportedCameras), [supportedCameras]);
  const canControl = hasPermission('printers:control');

  useEffect(() => {
    if (!showNotice) return;
    const handleClickOutside = (e: MouseEvent) => {
      if (noticeRef.current && !noticeRef.current.contains(e.target as Node)) {
        setShowNotice(false);
      }
    };
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        setShowNotice(false);
      }
    };
    document.addEventListener('mousedown', handleClickOutside);
    document.addEventListener('keydown', handleKeyDown);
    return () => {
      document.removeEventListener('mousedown', handleClickOutside);
      document.removeEventListener('keydown', handleKeyDown);
    };
  }, [showNotice]);

  const getCameraLabel = (cameraId: number): string => {
    if (cameraId === LIVEVIEW_CAMERA_CHAMBER) return t('camera.liveview.chamber');
    if (cameraId === LIVEVIEW_CAMERA_BIRDSEYE) return t('camera.liveview.birdseye');
    return t('camera.liveview.cameraNumber', { id: cameraId });
  };

  const switchMutation = useMutation({
    mutationFn: (cameraId: number) => api.setLiveviewCamera(printerId, cameraId),
    onMutate: async (cameraId) => {
      setPendingCameraId(cameraId);
      await queryClient.cancelQueries({ queryKey: ['printerStatus', printerId] });
      const previousStatus = queryClient.getQueryData<PrinterStatus>(['printerStatus', printerId]);
      if (previousStatus) {
        queryClient.setQueryData<PrinterStatus>(['printerStatus', printerId], {
          ...previousStatus,
          current_liveview: cameraId,
        });
      }
      return { previousStatus };
    },
    onSuccess: (_, cameraId) => {
      showToast(t('camera.liveview.switchedToast', { camera: getCameraLabel(cameraId) }));
      onSwitched?.(cameraId);
    },
    onError: (error: Error, _cameraId, context) => {
      if (context?.previousStatus) {
        queryClient.setQueryData(['printerStatus', printerId], context.previousStatus);
      }
      showToast(error.message || t('camera.liveview.switchFailed'), 'error');
    },
    onSettled: () => {
      setPendingCameraId(null);
    },
  });

  if (cameras.length <= 1) return null;

  const isTile = variant === 'tile';
  const isDisabled = !connected || !canControl || switchMutation.isPending;
  const sharedNotice = t('camera.liveview.sharedNotice');

  const getButtonTitle = (label: string): string => {
    if (!canControl) return t('printers.permission.noControl');
    if (!connected) return t('camera.liveview.disconnected');
    return `${label} — ${sharedNotice}`;
  };

  const renderIcon = (cameraId: number, isSwitching: boolean) => {
    const iconClass = 'w-3.5 h-3.5 flex-shrink-0';
    if (isSwitching) {
      return <Loader2 className={`${iconClass} animate-spin`} aria-hidden="true" />;
    }
    if (cameraId === LIVEVIEW_CAMERA_CHAMBER) {
      return <Video className={iconClass} aria-hidden="true" />;
    }
    if (cameraId === LIVEVIEW_CAMERA_BIRDSEYE) {
      return <Eye className={iconClass} aria-hidden="true" />;
    }
    return <Camera className={iconClass} aria-hidden="true" />;
  };

  const wrapperClass =
    variant === 'header'
      ? 'relative flex items-center gap-1'
      : variant === 'overlay'
        ? 'relative flex items-center gap-1'
        : 'relative flex items-center';

  const groupClass =
    variant === 'header'
      ? 'flex items-center bg-bambu-dark rounded p-0.5'
      : variant === 'overlay'
        ? 'flex items-center bg-black/70 backdrop-blur-sm border border-white/10 rounded-md p-0.5'
        : 'flex h-7 items-center rounded-md bg-black/70 p-0.5 backdrop-blur-sm';

  const buttonSizeClass =
    variant === 'header'
      ? 'px-2.5 py-1 text-xs'
      : variant === 'overlay'
        ? 'px-2 py-0.5 text-[11px]'
        : 'h-6 w-6 justify-center';

  return (
    <div className={wrapperClass} ref={noticeRef}>
      <div
        role="group"
        aria-label={t('camera.liveview.label')}
        title={sharedNotice}
        className={groupClass}
      >
        {cameras.map((cameraId) => {
          const label = getCameraLabel(cameraId);
          const isActive = currentCamera === cameraId;
          const isSwitching = switchMutation.isPending && pendingCameraId === cameraId;

          return (
            <button
              key={cameraId}
              type="button"
              disabled={isDisabled}
              aria-pressed={isActive}
              aria-busy={isSwitching || undefined}
              aria-label={isTile ? label : undefined}
              onClick={() => {
                if (isActive || isDisabled) return;
                switchMutation.mutate(cameraId);
              }}
              title={getButtonTitle(label)}
              className={`flex items-center gap-1 rounded whitespace-nowrap transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-bambu-green ${buttonSizeClass} ${
                isActive
                  ? 'bg-bambu-green text-white font-medium'
                  : 'text-bambu-gray hover:text-white disabled:opacity-50'
              } disabled:cursor-not-allowed`}
            >
              {renderIcon(cameraId, isSwitching)}
              {!isTile && <span>{label}</span>}
            </button>
          );
        })}
      </div>

      {!isTile && (
        <div className="relative">
          <button
            type="button"
            onClick={() => setShowNotice((prev) => !prev)}
            className={`p-1 rounded transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-bambu-green ${
              variant === 'overlay'
                ? 'bg-black/70 text-bambu-gray hover:text-white border border-white/10 backdrop-blur-sm'
                : 'text-bambu-gray hover:text-white hover:bg-bambu-dark-tertiary'
            }`}
            title={sharedNotice}
            aria-label={t('camera.liveview.infoLabel')}
            aria-expanded={showNotice}
            aria-controls={noticeId}
          >
            <Info className="w-3.5 h-3.5" aria-hidden="true" />
          </button>
          {showNotice && (
            <div
              id={noticeId}
              role="note"
              className={`absolute right-0 top-full mt-1.5 z-30 ${
                variant === 'overlay' ? 'w-48' : 'w-64'
              } rounded-md border border-bambu-dark-tertiary bg-bambu-dark-secondary px-2.5 py-2 text-xs text-bambu-gray shadow-xl`}
            >
              {sharedNotice}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
