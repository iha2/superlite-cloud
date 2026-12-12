import { Text } from "@astryxdesign/core/Text";

/** Empty-table message, inset to line up with the table's cell text. */
export function Empty({ children }: { children: string }) {
  return (
    <div style={{ padding: "16px 32px" }}>
      <Text color="secondary">{children}</Text>
    </div>
  );
}
