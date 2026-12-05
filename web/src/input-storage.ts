/** Private browser input buffer. It is removed after confirmed task admission. */
type Input = { files: File[]; savedAt: number };
function database(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    const open = indexedDB.open('gimnast-editor', 1);
    open.onupgradeneeded = () => open.result.createObjectStore('inputs');
    open.onsuccess = () => resolve(open.result);
    open.onerror = () => reject(open.error);
  });
}
export async function loadInput(account: number): Promise<Input | undefined> {
  const db = await database();
  try {
    const value = await new Promise<Input | undefined>((resolve, reject) => {
      const request = db.transaction('inputs').objectStore('inputs').get(account);
      request.onsuccess = () => resolve(request.result);
      request.onerror = () => reject(request.error);
    });
    return value && value.savedAt > Date.now() - 7 * 86400000 ? value : undefined;
  } finally { db.close(); }
}
export async function saveInput(account: number, files: File[]): Promise<void> {
  const db = await database();
  try {
    await new Promise<void>((resolve, reject) => {
      const transaction = db.transaction('inputs', 'readwrite');
      if (files.length) transaction.objectStore('inputs').put({ files, savedAt: Date.now() }, account);
      else transaction.objectStore('inputs').delete(account);
      transaction.oncomplete = () => resolve();
      transaction.onerror = () => reject(transaction.error);
    });
  } finally { db.close(); }
}
