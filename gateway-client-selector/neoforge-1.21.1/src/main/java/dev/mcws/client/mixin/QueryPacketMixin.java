package dev.mcws.client.mixin;

import dev.mcws.client.SelectorPayload;
import dev.mcws.client.SelectorSession;
import net.minecraft.network.FriendlyByteBuf;
import net.minecraft.network.protocol.login.ClientboundCustomQueryPacket;
import net.minecraft.network.protocol.login.custom.CustomQueryPayload;
import net.minecraft.resources.ResourceLocation;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfoReturnable;

@Mixin(value=ClientboundCustomQueryPacket.class,priority=2000)
public abstract class QueryPacketMixin {
    @Inject(method="readPayload",at=@At("HEAD"),cancellable=true)
    private static void mcws$read(ResourceLocation channel,FriendlyByteBuf input,CallbackInfoReturnable<CustomQueryPayload> result) {
        if (!channel.toString().equals("mcws:select")) return;
        int length=input.readableBytes();
        if (length<=0 || length>SelectorSession.MAX_BYTES) throw new IllegalArgumentException("Invalid world-selector login payload size");
        byte[] data=new byte[length];input.readBytes(data);
        result.setReturnValue(new SelectorPayload(channel,data));
    }
}
