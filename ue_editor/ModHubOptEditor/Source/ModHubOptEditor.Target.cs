using UnrealBuildTool;

public class ModHubOptEditorTarget : TargetRules
{
    public ModHubOptEditorTarget(TargetInfo Target) : base(Target)
    {
        Type = TargetType.Editor;
        DefaultBuildSettings = BuildSettingsVersion.Latest;
        IncludeOrderVersion = EngineIncludeOrderVersion.Latest;
        ExtraModuleNames.AddRange(new string[] { "ModHubOptEditor" });
    }
}
