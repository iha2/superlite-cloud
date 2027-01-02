import { Center } from "@astryxdesign/core/Center";
import { Heading } from "@astryxdesign/core/Heading";
import { Link } from "@astryxdesign/core/Link";
import { VStack } from "@astryxdesign/core/VStack";

export default function NotFound() {
  return (
    <Center minHeight="100dvh">
      <VStack gap={3} align="center">
        <Heading level={1}>Page not found</Heading>
        <Link href="/runs">Go to runs</Link>
      </VStack>
    </Center>
  );
}
