/**
 * Preparazione delle immagini da mostrare direttamente al modello: ridimensiona (lato massimo) e ricodifica in JPEG
 * nel browser, così il carico resta leggero e l'EXIF (posizione GPS delle foto da telefono) non parte. Il backend
 * ripete comunque la validazione e la ricodifica.
 */

export const CHAT_IMAGE_MAX_SIDE = 1600;
export const CHAT_IMAGE_QUALITY = 0.85;
/** Senza canvas si manda il file com'è, ma solo se è abbastanza piccolo. */
export const CHAT_IMAGE_RAW_LIMIT = 8 * 1024 * 1024;

export class ImagePrepareError extends Error {}

function readAsDataUrl(file: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => (typeof reader.result === "string" ? resolve(reader.result) : reject(new Error("lettura")));
    reader.onerror = () => reject(reader.error ?? new Error("lettura"));
    reader.readAsDataURL(file);
  });
}

function canvasToBlob(canvas: HTMLCanvasElement, quality: number): Promise<Blob | null> {
  return new Promise((resolve) => canvas.toBlob((b) => resolve(b), "image/jpeg", quality));
}

/** Converte un'immagine in data-URI JPEG con lato massimo `maxSide`. Solleva ImagePrepareError con un messaggio italiano. */
export async function prepareChatImage(
  file: File,
  maxSide: number = CHAT_IMAGE_MAX_SIDE,
  quality: number = CHAT_IMAGE_QUALITY
): Promise<string> {
  const rawFallback = async (): Promise<string> => {
    if (file.size > CHAT_IMAGE_RAW_LIMIT) {
      throw new ImagePrepareError(`«${file.name}» è troppo grande per essere inviata: riducila e riprova.`);
    }
    try {
      return await readAsDataUrl(file);
    } catch {
      throw new ImagePrepareError(`Non riesco a leggere «${file.name}».`);
    }
  };

  if (typeof createImageBitmap !== "function" || typeof document === "undefined") return rawFallback();

  let bitmap: ImageBitmap;
  try {
    bitmap = await createImageBitmap(file, { imageOrientation: "from-image" });
  } catch {
    return rawFallback();
  }
  try {
    const scale = Math.min(1, maxSide / Math.max(bitmap.width, bitmap.height));
    const width = Math.max(1, Math.round(bitmap.width * scale));
    const height = Math.max(1, Math.round(bitmap.height * scale));
    const canvas = document.createElement("canvas");
    canvas.width = width;
    canvas.height = height;
    const ctx = canvas.getContext("2d");
    if (!ctx) return await rawFallback();
    ctx.fillStyle = "#ffffff"; // PNG con trasparenza: sfondo bianco, non nero
    ctx.fillRect(0, 0, width, height);
    ctx.drawImage(bitmap, 0, 0, width, height);
    const blob = await canvasToBlob(canvas, quality);
    if (!blob) return await rawFallback();
    return await readAsDataUrl(blob);
  } catch (err) {
    if (err instanceof ImagePrepareError) throw err;
    return rawFallback();
  } finally {
    bitmap.close?.();
  }
}
