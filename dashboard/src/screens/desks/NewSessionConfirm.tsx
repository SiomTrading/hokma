import { Button, Modal } from "@/design";
import { useI18n } from "@/i18n";

interface Props {
  onConfirm: () => void;
  onCancel: () => void;
}

/** Asked before the chat of the desk starts a new session: the current one is saved, never deleted (SPEC-045). Same shape as OpusConfirm. */
export function NewSessionConfirm({ onConfirm, onCancel }: Props) {
  const { t } = useI18n();
  return (
    <Modal label={t("desks.chat.newSession.title")} onClose={onCancel} style={{ width: "min(440px, 94vw)" }}>
      <div style={{ display: "flex", flexDirection: "column", gap: 14, padding: 22 }}>
        <h2 className="h1">{t("desks.chat.newSession.title")}</h2>
        <p className="p">{t("desks.chat.newSession.body")}</p>
        <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
          <Button variant="ghost" onClick={onCancel}>{t("desks.chat.newSession.cancel")}</Button>
          <Button variant="primary" onClick={onConfirm}>{t("desks.chat.newSession.ok")}</Button>
        </div>
      </div>
    </Modal>
  );
}
