package dev.mcws.client;

import net.minecraft.network.FriendlyByteBuf;
import net.minecraft.network.protocol.login.custom.CustomQueryPayload;
import net.minecraft.resources.ResourceLocation;

public record SelectorPayload(ResourceLocation id,byte[] data) implements CustomQueryPayload {
    public SelectorPayload { data=data.clone(); }
    @Override public void write(FriendlyByteBuf output) { output.writeBytes(data); }
}
