package cadgit
import org.junit.Assert.*
import org.junit.Test
class RulesTest {
    @Test fun rules() {
        assertEquals("dock-door", Rules.slug("Dock Door")); assertTrue(Rules.isLfs(Rules.GITATTRIBUTES, "a/b/Part.STEP")); assertFalse(Rules.isLfs(Rules.GITATTRIBUTES, "README.md")); assertFalse(Rules.isLfs(Rules.GITATTRIBUTES, "x.svg"))
        assertEquals(listOf("_reference/a/P.f3d", "a/P.step", "a/p.STL"), Rules.designSet(listOf("a/P.step", "a/p.STL", "b/P.step", "_reference/a/P.f3d", "a/P.md"), "a/P.step").sortedBy { it })
        assertTrue(Rules.newer("v1.10.0", "1.9.3")); assertFalse(Rules.newer("1.4.0", "1.4.0"))
    }
}
