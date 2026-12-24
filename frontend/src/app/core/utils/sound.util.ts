/**
 * Module: core/utils/sound.util.ts
 * Nhiệm vụ: Phát âm báo thu tiền thành công trên POS bằng Web Audio API
 *           (không phụ thuộc file MP3 ngoài) và lưu tùy chọn bật/tắt vào localStorage.
 */

const POS_SOUND_STORAGE_KEY = 'fruitstore_pos_sound_v1';

export function isPosSoundEnabled(): boolean {
  try {
    const raw = localStorage.getItem(POS_SOUND_STORAGE_KEY);
    if (raw === null) return true;
    return raw !== 'false';
  } catch {
    return true;
  }
}

export function setPosSoundEnabled(enabled: boolean): void {
  try {
    localStorage.setItem(POS_SOUND_STORAGE_KEY, enabled ? 'true' : 'false');
  } catch {
    // Bỏ qua nếu localStorage bị chặn
  }
}

export function playPaymentSuccessSound(): void {
  try {
    const AudioCtx =
      window.AudioContext ||
      (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
    if (!AudioCtx) return;

    const ctx = new AudioCtx();
    const now = ctx.currentTime;
    const notes = [523.25, 659.25, 783.99]; // C5 -> E5 -> G5

    notes.forEach((freq, idx) => {
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = 'sine';
      osc.frequency.setValueAtTime(freq, now + idx * 0.09);

      gain.gain.setValueAtTime(0.0001, now + idx * 0.09);
      gain.gain.exponentialRampToValueAtTime(0.18, now + idx * 0.09 + 0.02);
      gain.gain.exponentialRampToValueAtTime(0.0001, now + idx * 0.09 + 0.28);

      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start(now + idx * 0.09);
      osc.stop(now + idx * 0.09 + 0.3);
    });

    window.setTimeout(() => {
      void ctx.close().catch(() => {});
    }, 800);
  } catch {
    // Bỏ qua trong môi trường không hỗ trợ audio hoặc autoplay bị chặn
  }
}
