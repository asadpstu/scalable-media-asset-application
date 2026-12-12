export interface PersistedUpload {
  uploadId: string;
  assetId: string;
  file: File;
  /** Absent in uploads saved by older versions of the console. */
  assetType?: string;
  metadataText: string;
  processingProfile: string;
  processedClipMode: string;
  frameExtractionMode: string;
  frameIntervalSeconds: number | null;
  createdAt: number;
}

const DB_NAME = "assetflow-upload-state";
const STORE_NAME = "uploads";
const VERSION = 1;

function openDb(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open(DB_NAME, VERSION);
    request.onupgradeneeded = () => {
      const db = request.result;
      if (!db.objectStoreNames.contains(STORE_NAME)) {
        db.createObjectStore(STORE_NAME, { keyPath: "uploadId" });
      }
    };
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  });
}

export async function saveUpload(upload: PersistedUpload): Promise<void> {
  const db = await openDb();
  await new Promise<void>((resolve, reject) => {
    const tx = db.transaction(STORE_NAME, "readwrite");
    tx.objectStore(STORE_NAME).put(upload);
    tx.oncomplete = () => resolve();
    tx.onerror = () => reject(tx.error);
  });
  db.close();
}

export async function removeUpload(uploadId: string): Promise<void> {
  const db = await openDb();
  await new Promise<void>((resolve, reject) => {
    const tx = db.transaction(STORE_NAME, "readwrite");
    tx.objectStore(STORE_NAME).delete(uploadId);
    tx.oncomplete = () => resolve();
    tx.onerror = () => reject(tx.error);
  });
  db.close();
}

export async function listUploads(): Promise<PersistedUpload[]> {
  const db = await openDb();
  const result = await new Promise<PersistedUpload[]>((resolve, reject) => {
    const tx = db.transaction(STORE_NAME, "readonly");
    const request = tx.objectStore(STORE_NAME).getAll();
    request.onsuccess = () => resolve(request.result as PersistedUpload[]);
    request.onerror = () => reject(request.error);
  });
  db.close();
  return result.sort((a, b) => b.createdAt - a.createdAt);
}
