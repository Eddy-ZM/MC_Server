package dev.ziwen.mcws.core;

import java.util.Map;
import net.minecraftforge.fml.relauncher.FMLLaunchHandler;
import net.minecraftforge.fml.relauncher.IFMLLoadingPlugin;

@IFMLLoadingPlugin.Name("MCWS Pre-world Client Selector")
@IFMLLoadingPlugin.MCVersion("1.12.2")
@IFMLLoadingPlugin.TransformerExclusions({"dev.ziwen.mcws.core"})
public final class LoadingPlugin implements IFMLLoadingPlugin {
    public String[] getASMTransformerClass(){return FMLLaunchHandler.side()!=null&&FMLLaunchHandler.side().isClient()?new String[]{"dev.ziwen.mcws.core.NetworkTransformer"}:new String[0];}
    public String getModContainerClass(){return null;}
    public String getSetupClass(){return null;}
    public void injectData(Map<String,Object> data){}
    public String getAccessTransformerClass(){return null;}
}
