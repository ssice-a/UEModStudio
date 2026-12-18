using UnrealBuildTool;

public class ModHubOptEditor : ModuleRules
{
    public ModHubOptEditor(ReadOnlyTargetRules Target) : base(Target)
    {
        PCHUsage = PCHUsageMode.UseExplicitOrSharedPCHs;
        PublicDependencyModuleNames.AddRange(new string[] {
            "Core", "CoreUObject", "Engine", "InputCore", "UMG", "Slate", "SlateCore", "AnimGraphRuntime"
        });
        PrivateDependencyModuleNames.AddRange(new string[] {
            "SlateNullRenderer", "UnrealEd", "BlueprintGraph", "KismetCompiler", "UMGEditor", "AnimGraph",
            "Kismet", "AssetRegistry", "AssetTools", "EditorFramework"
        });
    }
}
