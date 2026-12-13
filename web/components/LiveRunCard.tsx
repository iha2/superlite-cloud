import { Badge } from "@astryxdesign/core/Badge";
import { Card } from "@astryxdesign/core/Card";
import { Divider } from "@astryxdesign/core/Divider";
import { HStack } from "@astryxdesign/core/HStack";
import { Icon } from "@astryxdesign/core/Icon";
import { StatusDot } from "@astryxdesign/core/StatusDot";
import { Text } from "@astryxdesign/core/Text";
import { VStack } from "@astryxdesign/core/VStack";

export function LiveRunCard() {
  return (
    <Card elevation="high" padding={4}>
      <VStack gap={3}>
        <HStack gap={2} align="center" justify="between">
          <HStack gap={2} align="center">
            <StatusDot variant="success" label="Running" isPulsing />
            <Text type="code" weight="semibold">login_fix</Text>
          </HStack>
          <Badge variant="success" label="live" />
        </HStack>
        <Divider />
        <HStack gap={2} align="center">
          <Icon icon="check" color="success" size="sm" />
          <Text size="sm">Plan approved</Text>
        </HStack>
        <HStack gap={2} align="center">
          <StatusDot variant="accent" label="In progress" isPulsing />
          <Text size="sm">3 agents building in parallel</Text>
        </HStack>
        <HStack gap={2} align="center">
          <Icon icon="check" color="success" size="sm" />
          <Text size="sm">Branch pushed: superlite/sessions/login-fix</Text>
        </HStack>
      </VStack>
    </Card>
  );
}
