<#import "template.ftl" as layout>
<@layout.registrationLayout displayMessage=false; section>
    <#if section = "header">
        <#if messageHeader?has_content>
            ${msg(messageHeader)}
        <#else>
            ${msg("infoTitle")}
        </#if>
    <#elseif section = "form">
        <div id="kc-info-message" class="nexus-status">
            <#if (message.summary)?has_content>
                <p class="instruction nexus-status-message">${message.summary}<#if requiredActions?has_content><#list requiredActions>: <strong><#items as reqActionItem>${msg("requiredAction." + reqActionItem)}<#sep>, </#items></strong></#list></#if></p>
            </#if>
            <#if !(skipLink?? && (!skipLink?is_boolean || skipLink))>
                <#if pageRedirectUri?has_content>
                    <div class="nexus-status-actions">
                        <a id="backToApplication" class="nx-btn nx-btn-primary" href="${pageRedirectUri}">${msg("backToApplication")}</a>
                    </div>
                <#elseif actionUri?has_content>
                    <div class="nexus-status-actions">
                        <a id="proceedWithAction" class="nx-btn nx-btn-primary" href="${actionUri}">${msg("proceedWithAction")}</a>
                    </div>
                <#elseif (client.baseUrl)?has_content>
                    <div class="nexus-status-actions">
                        <a id="backToApplication" class="nx-btn nx-btn-primary" href="${client.baseUrl}">${msg("backToApplication")}</a>
                    </div>
                </#if>
            </#if>
        </div>
    </#if>
</@layout.registrationLayout>
