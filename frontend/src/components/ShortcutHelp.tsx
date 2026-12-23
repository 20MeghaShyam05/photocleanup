import { Modal } from "../ui";

const KEYS: [string, string][] = [
  ["← →", "Move between photos"],
  ["↑ ↓", "Previous or next group"],
  ["K", "Keep the photo"],
  ["D", "Delete the photo"],
  ["B", "Keep best only"],
  ["A", "Keep all"],
  ["C", "Compare the photo with the best"],
  ["Space", "View full size"],
  ["Enter", "Mark reviewed and go to the next group"],
  ["Z", "Undo the last decision"],
  ["?", "Show this list"],
];

export function ShortcutHelp({ onClose }: { onClose: () => void }) {
  return (
    <Modal title="Keyboard shortcuts" onClose={onClose}>
      <table>
        <tbody>
          {KEYS.map(([key, what]) => (
            <tr key={key}>
              <td style={{ padding: "4px 20px 4px 0" }}>
                {key.split(" ").map((k) => (
                  <kbd key={k}>{k}</kbd>
                ))}
              </td>
              <td>{what}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className="muted" style={{ marginBlock: 16 }}>
        In the Blurry tab the arrows move through the grid, and K and D apply to all selected photos.
      </p>
      <button onClick={onClose}>Close</button>
    </Modal>
  );
}
