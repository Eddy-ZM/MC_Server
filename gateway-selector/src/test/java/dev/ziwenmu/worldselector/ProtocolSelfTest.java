package dev.ziwenmu.worldselector;
import java.nio.charset.StandardCharsets;
public final class ProtocolSelfTest {
    public static void main(String[] args) throws Exception {
        String value=ControlProtocol.signature("a".repeat(64),"/api/gateway-control/example/catalog","1800000000","b".repeat(32),
                "{\"uuid\":\"12345678-1234-4234-8234-123456789abc\",\"name\":\"ExamplePlayer\"}".getBytes(StandardCharsets.UTF_8));
        if (!value.equals(args[0])) throw new AssertionError("HMAC protocol mismatch");
        System.out.println("PASS: Java/Python HMAC-SHA256 protocol agrees");
    }
}
